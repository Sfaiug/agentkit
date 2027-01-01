"""A write waking a landing line leaves ended histories compact under the lander lock."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from test_delivery_parsed_selection import Selection
from fixtures.sandbox import parses
from agentkit import config, gitcall, land, look, menu, orch, parsed, record, update


class LandingMembers(Selection):
    def setUp(self):
        super().setUp()
        self.turn = config.RUNS / ".merge-acme.lock"
        self.lock = self.turn.with_suffix(".lander.lock")
        self.launch = self.stack.enter_context(patch.object(orch, "start_in_slice", return_value=True))
        self.stack.enter_context(patch.object(orch, "scope_oom_policy", return_value=False))
        self.stack.enter_context(patch.object(orch, "slice_memory_max_mb", return_value=4096))

    def wait(self, joined, **verdict):
        return {"line": self.turn.name, "joined": joined, **verdict}

    def names(self):
        return [directory.name for directory, _ in land.line(self.turn)]

    def compact(self, path):
        self.assertIsNone(parsed.kept(path, record._state))
        self.assertLessEqual(parsed.kept(path, record._named)[1].keys(), set(record._NAMED_FIELDS))

    def wake(self, warm):
        old = [self.receipt(f"old-{n}", state=ending, waiting_on=self.wait(0, land="old"))[1]
               for n, ending in enumerate(record.ENDED)]
        joining, _ = self.receipt("joining", state="running")
        if warm:
            record.branches(self.repo)
        with self.lock.open("a") as probe:
            def locked(_):
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

            with self.on_stat(old[0], locked) as checked, parses() as opened:
                with record.record(joining) as state:
                    state.update(state="waiting", waiting_on=self.wait(1))
            self.assertIn(old[0].parent.name, checked)
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0][-2:], ["--lander", self.turn.name])
        for path in old:
            self.assertEqual(opened.count(path.parent.name), 0 if warm else 1)
            self.compact(path)
        with parses() as again:
            self.assertEqual(self.names(), ["joining"])
        self.assertEqual(again, [])

    def test_wake_after_branch_names_were_read(self):
        self.wake(True)

    def test_cold_wake(self):
        self.wake(False)

    def test_waking_only_looks_for_a_predecessor_when_a_green_change_names_one(self):
        from agentkit import watch

        self.receipt("archived")
        self.receipt("first", state="waiting", waiting_on=self.wait(1))
        after = {"prior": "a" * 40}
        self.receipt("repair", state="waiting", waiting_on=self.wait(2, fix="red", after=after))

        def wake(expected, members=None):
            with self.on_stat() as seen, patch.object(watch, "resumes", return_value={}), \
                    patch.object(watch, "launch_resume", return_value=123) as launch:
                self.assertEqual(land.deliver_next(self.turn, members=members), bool(expected))
            if members is None:
                self.assertEqual(seen.count("archived"), 1)
            self.assertEqual([call.args[0] for call in launch.call_args_list], expected)

        wake([])
        for extra in ({}, {"after": {}}):
            self.receipt("first", state="waiting", waiting_on=self.wait(1, land="green", **extra))
            wake(["first"])
        self.receipt("first", state="waiting", waiting_on=self.wait(1, land="green", after=after))
        members = land.line(self.turn)
        self.receipt("prior", state="running", line_pass="a" * 40, step="done-when")
        wake([], members)
        self.receipt("prior", state="pass", merged=True)
        wake(["first"], members)

    def test_a_sibling_wake_preserves_the_first_and_updated_menu_census(self):
        self.receipt("ready", state="waiting", waiting_on=self.wait(1))
        save = menu._RunRecords.save

        def wake_then_save(census, dirs, went=None):
            self.assertTrue(sibling.submit(land.start_line, self.turn).result())
            save(census, dirs, went)

        with ThreadPoolExecutor(1) as sibling, patch.object(menu, "_RUN_RECORDS", None):
            for changed in (19, 0, 5):
                for n in range(changed):
                    self.receipt(f"old-{n}", notes=f"saved with {changed} changes")
                expected = [(d, record.read_state(d)) for d in record.run_dirs()]
                with look.one_look(), patch.object(menu._RunRecords, "save", wake_then_save):
                    self.assertEqual(menu.run_records(), expected)

                menu._RUN_RECORDS.close()
                menu._RUN_RECORDS = None
                parsed._KEPT.clear()
                with parses() as opened:
                    self.assertEqual(menu.run_records(), expected)
                    self.assertEqual(self.names(), ["ready"])
                    self.assertEqual(record.runs(), expected)
                with self.subTest(changed=changed):
                    self.assertEqual(opened, [])
            menu._RUN_RECORDS.close()
        self.assertEqual(self.launch.call_count, 3)

    def test_sibling_ranking_during_census_preserves_replacements_for_save(self):
        self.receipt("ready", state="waiting", waiting_on=self.wait(1))
        save = menu._RunRecords.save

        with ThreadPoolExecutor(1) as sibling, patch.object(menu, "_RUN_RECORDS", None):
            for kind in ("ended", "malformed"):
                for phase in ("first", "warm"):
                    if phase == "first" and menu._RUN_RECORDS is not None:
                        menu._RUN_RECORDS.close()
                        menu._RUN_RECORDS = None
                        (config.STATE / menu.RUN_RECORDS).unlink(missing_ok=True)
                        parsed._KEPT.clear()
                    active, path = self.receipt("active", state="running", notes=f"{kind}-{phase}")
                    if phase == "warm":
                        menu.run_records()
                    expected = [(d, record.read_state(d)) for d in record.run_dirs()]
                    original = dict(expected)[active]

                    def replace_then_save(census, dirs, went=None, *, k=kind, p=phase):
                        self.assertTrue(parsed.CENSUS_LOCK.locked())
                        if k == "ended":
                            self.receipt("active", state="pass", notes=f"ended-{p}")
                        else:
                            self.receipt("active", raw='{"state":')
                        self.assertEqual(sibling.submit(self.names).result(), ["ready"])
                        kept = parsed.kept(path, record._state)
                        self.assertIsNotNone(kept)
                        self.assertEqual(kept[1], original)
                        save(census, dirs, went)

                    with look.one_look(), patch.object(menu._RunRecords, "save", replace_then_save):
                        shown = menu.run_records()
                    self.assertEqual(shown, expected)
                    row = menu._RUN_RECORDS.db.execute(
                        "SELECT value FROM records WHERE name = 'active'").fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(json.loads(row[0])[1], original)
                    if phase == "first" and kind == "ended":
                        # Once outside the census window, another lookup compacts the outdated whole.
                        self.assertEqual(self.names(), ["ready"])
                        self.compact(path)

                    fresh = menu.run_records()
                    if kind == "ended":
                        self.assertEqual(dict(fresh)[active]["state"], "pass")
                        self.assertEqual(dict(fresh)[active]["notes"], f"ended-{phase}")
                        menu._RUN_RECORDS.close()
                        menu._RUN_RECORDS = None
                        parsed._KEPT.clear()
                        with parses() as opened:
                            self.assertEqual(menu.run_records(), fresh)
                        with self.subTest(kind=kind, phase=phase):
                            self.assertEqual(opened, [])
                    else:
                        self.assertNotIn(active, dict(fresh))
            menu._RUN_RECORDS.close()

    def test_transient_stat_error_during_census_preserves_whole_record_for_save(self):
        self.receipt("ready", state="waiting", waiting_on=self.wait(1))
        _, path = self.receipt("active", state="waiting", waiting_on=self.wait(2), notes="steady")
        save = menu._RunRecords.save

        with ThreadPoolExecutor(1) as sibling, patch.object(menu, "_RUN_RECORDS", None):
            for reader in ("selective", "full"):
                for phase in ("first", "warm"):
                    if phase == "first" and menu._RUN_RECORDS is not None:
                        menu._RUN_RECORDS.close()
                        menu._RUN_RECORDS = None
                        (config.STATE / menu.RUN_RECORDS).unlink(missing_ok=True)
                        parsed._KEPT.clear()
                    expected = [(d, record.read_state(d)) for d in record.run_dirs()]

                    def fail_stat_then_save(census, dirs, went=None, *, r=reader):
                        with self.fail_on(os, "stat", path):
                            if r == "selective":
                                self.assertEqual(sibling.submit(self.names).result(), ["ready"])
                            else:
                                self.assertEqual([d.name for d, _ in sibling.submit(record.runs).result()],
                                                 ["ready"])
                        self.assertIsNotNone(parsed.kept(path, record._state))
                        save(census, dirs, went)

                    with look.one_look(), patch.object(menu._RunRecords, "save", fail_stat_then_save):
                        self.assertEqual(menu.run_records(), expected)

                    menu._RUN_RECORDS.close()
                    menu._RUN_RECORDS = None
                    parsed._KEPT.clear()
                    with parses() as opened:
                        self.assertEqual(menu.run_records(), expected)
                    with self.subTest(reader=reader, phase=phase):
                        self.assertEqual(opened, [])
            menu._RUN_RECORDS.close()

    def test_sibling_full_scan_during_census_preserves_whole_record_across_non_object_replacement(self):
        save = menu._RunRecords.save

        with ThreadPoolExecutor(1) as sibling, patch.object(menu, "_RUN_RECORDS", None):
            for reader in ("runs", "path_only"):
                for phase in ("first", "warm"):
                    if menu._RUN_RECORDS is not None:
                        menu._RUN_RECORDS.close()
                        menu._RUN_RECORDS = None
                    (config.STATE / menu.RUN_RECORDS).unlink(missing_ok=True)
                    parsed._KEPT.clear()
                    active, path = self.receipt("active", state="running", notes=f"{reader}-{phase}")
                    if phase == "warm":
                        menu.run_records()
                    expected = [(active, record.read_state(active))]
                    original = expected[0][1]

                    def replace_then_save(census, dirs, went=None, *, r=reader):
                        self.receipt("active", raw="[]")
                        if r == "runs":
                            self.assertEqual(sibling.submit(record.runs).result(), [])
                        else:
                            self.assertIsNone(sibling.submit(parsed.read, path, record._state).result())
                        kept = parsed.kept(path, record._state)
                        self.assertIsNotNone(kept)
                        self.assertEqual(kept[1], original)
                        save(census, dirs, went)

                    with look.one_look(), patch.object(menu._RunRecords, "save", replace_then_save):
                        self.assertEqual(menu.run_records(), expected)
                    row = menu._RUN_RECORDS.db.execute(
                        "SELECT value FROM records WHERE name = 'active'").fetchone()
                    with self.subTest(reader=reader, phase=phase):
                        self.assertIsNotNone(row)
                        self.assertEqual(json.loads(row[0])[1], original)
                    self.assertEqual(menu.run_records(), [])
                    self.assertIsNone(menu._RUN_RECORDS.db.execute(
                        "SELECT value FROM records WHERE name = 'active'").fetchone())
                    # Outside the census lock, a non-object receipt is still cached as None.
                    self.assertEqual(record.runs(), [])
                    with parses() as opened:
                        self.assertEqual(record.runs(), [])
                    self.assertEqual(opened, [])
            menu._RUN_RECORDS.close()

    def test_menu_own_scan_caches_non_object_replacement_and_evicts_missing_uncensused_receipts(self):
        for incremental in (False, True):
            with self.subTest(rest_may_lag=incremental), patch.object(menu, "_RUN_RECORDS", None):
                (config.STATE / menu.RUN_RECORDS).unlink(missing_ok=True)
                parsed._KEPT.clear()
                for entry in list(config.RUNS.iterdir()):
                    shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
                for name in ("nonobject", "missing"):
                    (config.RUNS / name).mkdir()
                try:
                    self.assertEqual(menu.run_records(rest_may_lag=incremental), [])
                    _, broken = self.receipt("nonobject", state="running")
                    _, missing = self.receipt("missing", state="running")
                    self.assertEqual(len(record.runs()), 2)

                    self.receipt("nonobject", raw="[]")
                    missing.unlink()

                    self.assertEqual(menu.run_records(rest_may_lag=incremental), [])
                    with patch.object(record, "_parsed", wraps=record._parsed) as parsed_calls:
                        self.assertEqual(menu.run_records(rest_may_lag=incremental), [])
                        self.assertEqual(menu.run_records(rest_may_lag=incremental), [])
                    self.assertEqual(parsed_calls.call_count, 0)
                    self.assertIsNone(parsed.kept(missing, record._state))
                finally:
                    if menu._RUN_RECORDS is not None:
                        menu._RUN_RECORDS.close()

    def test_a_busy_lander_skips_the_scan_and_the_next_start_retries(self):
        self.receipt("ready", state="waiting", waiting_on=self.wait(1))
        with self.lock.open("a") as lock, self.on_stat() as checked, parses() as opened:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(land.start_line(self.turn))
        self.assertEqual((checked, opened), ([], []))
        self.launch.assert_not_called()
        self.assertTrue(land.start_line(self.turn))
        self.launch.assert_called_once()

    def test_green_stack_then_repairs_then_join_order(self):
        self.receipt("ahead", state="running", waiting_on=self.wait(9, land="base"),
                     **record.process_owner())
        self.receipt("behind", state="waiting",
                     waiting_on=self.wait(1, land="tip", after={"ahead": "base"}))
        self.receipt("repair", state="waiting", repair=True, waiting_on=self.wait(8))
        self.receipt("fix", state="waiting", waiting_on=self.wait(3, land="red", fix={}))
        self.receipt("also", state="waiting", waiting_on=self.wait(3))
        self.receipt("first", state="waiting", waiting_on=self.wait(2))
        self.receipt("merged", state="waiting", merged=True, waiting_on=self.wait(0))
        self.receipt("other", state="waiting", waiting_on=self.wait(0, line=".merge-other.lock"))
        self.receipt("broken", state="waiting", waiting_on=self.wait("bad"))
        self.assertEqual(self.names(), ["ahead", "behind", "repair", "first", "also", "fix"])
        self.receipt("ahead", state="waiting", waiting_on=self.wait(9, land="replacement"))
        self.assertEqual(self.names()[:2], ["behind", "ahead"])

    def test_checking_install_priority_keeps_ended_runs_compact(self):
        repo = update.agentkit_dir()
        gitcall.git(self.root, "init", "-q", str(repo))
        gitcall.git(repo, "remote", "add", "origin", "acme/tools")
        held = config.TMP / update.PUT_BACK
        held.mkdir(parents=True)
        (held / "handed").write_text('{"seat":"acme","at":1}')
        seat = {"launched_session": "acme", "pr": "https://github.com/acme/tools/pull/1"}
        _, old = self.receipt("old", started_at=2, **seat)
        self.receipt("late", state="waiting", started_at=3, waiting_on=self.wait(2), **seat)
        self.receipt("early", state="waiting", waiting_on=self.wait(1))
        record.branches(self.repo)
        with parses() as opened:
            self.assertEqual(self.names(), ["late", "early"])
        self.assertNotIn("old", opened)
        self.compact(old)

    def test_replacements_removals_and_read_recovery(self):
        def replace(state):
            before = path.stat()
            self.receipt("changed", state=state, waiting_on=self.wait(1))
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        _, path = self.receipt("changed", state="stopped", waiting_on=self.wait(1))
        self.assertEqual(self.names(), [])
        replace("waiting")
        new, _ = self.receipt("new", state="waiting", waiting_on=self.wait(2))
        self.assertEqual(self.names(), ["changed", "new"])
        shutil.rmtree(new)
        replace("stopped")
        self.assertEqual(self.names(), [])
        self.compact(path)
        self.receipt("changed", raw="{")
        self.receipt("bad", raw="[]")
        self.assertEqual(self.names(), [])
        replace("waiting")
        with self.fail_on(Path, "open", path):
            self.assertEqual(self.names(), [])
        self.assertEqual(self.names(), ["changed"])

    def test_the_line_shares_the_menu_snapshot_but_unended_always_reads_now(self):
        here, _ = self.receipt("here", state="waiting", waiting_on=self.wait(1))
        self.receipt("old")
        with look.one_look():
            snapshot = record.runs()
            self.receipt("here", state="pass", waiting_on=self.wait(1))
            new, _ = self.receipt("new", state="waiting", waiting_on=self.wait(2))
            self.assertEqual(land.line(self.turn), [(here, dict(snapshot)[here])])
            self.assertEqual(record.unended(), [(new, record.read_state(new))])
            missing, _ = self.receipt("missing", raw="{}")
            odd, _ = self.receipt("odd", state="unknown")
            self.assertEqual(record.unended(), [(d, record.read_state(d)) for d in (missing, new, odd)])
            self.assertIs(record.runs(), snapshot)
            self.assertEqual(self.names(), ["here"])
        self.assertEqual(self.names(), ["new"])


if __name__ == "__main__":
    unittest.main()
