"""A seat's tasks and decision need its whole records, but only replacements from peers."""

import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from test_run_records_read_once import write
from agentkit import config, look, menu, orch, parsed, record, statusbar, transitions, watch


def retained():
    return [Path(path).parent.name for (path, _), entry in parsed._KEPT.items()
            if isinstance(entry.value, dict) and "detail" in entry.value] + [
        d.name for d in getattr(menu._SEAT_RECORDS, "recovered", {})]


def unreadable(*directories):
    blocked, opening = {directory / "run.json" for directory in directories}, Path.open
    return patch.object(Path, "open", lambda path, *a, **kw:
                        (_ for _ in ()).throw(PermissionError(path)) if path in blocked else opening(path, *a, **kw))


def fresh(root):
    config.RUNS, config.STATE, config.TMP = (root / name for name in ("runs", "state", "tmp"))
    with patch.object(parsed, "FRESH", 0), parses() as opened:
        tasks = menu.seat_tasks("api")
    return [task.run for task in tasks], opened, retained()


class SeatRecords(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        for key in ("_RUN_RECORDS", "_SEAT_RECORDS"):
            self.stack.enter_context(patch.object(menu, key, None))
            self.stack.callback(lambda key=key: getattr(menu, key) and getattr(menu, key).close())
        self.mine = config.RUNS / "build"
        write(self.mine, launched_session="api", state="running", title="Fix", branch="ak/fix")

    def same(self, name="api"):
        view = menu.seat_records(name)
        full = menu.run_records()
        self.assertEqual(watch.own_runs(name, view), watch.own_runs(name, full))
        self.assertEqual(transitions.supersession_index(view), transitions.supersession_index(full))
        self.assertEqual([(t.run, *t) for t in menu.seat_tasks(name)],
                         [(t.run, *t) for t in menu.seat_tasks(name, full)])
        return view

    def test_replacements_ownership_and_tasks_follow_files_and_renames(self):
        peer = config.RUNS / "review"
        write(peer, session="web", title="Fix", merged=True, finished_at=20)
        write(config.RUNS / "again", launched_session="web", started_at=30, **{"from": "ak/fix"})
        write(config.RUNS / "legacy", session="api", state="running", step="reviewer")
        write(config.RUNS / "auto", launched_session="api", unattended=True, state="running")
        write(config.RUNS / "broken", launched_session="api")
        (config.RUNS / "broken" / "run.json").write_text("{")
        with unreadable(config.RUNS / "auto"):      # before any full census holds its row
            view = self.same()
        self.assertEqual([d.name for d, _ in watch.own_runs("api", view)], ["build", "legacy"])
        index = transitions.supersession_index(view)
        self.assertEqual(transitions.superseded_by(dict(view)[self.mine], index=index), "again")
        self.assertEqual(transitions.superseded_by(dict(view)[self.mine], index=index,
                                                   merged_only=True), "review")

        path = peer / "run.json"
        before = path.stat()
        write(peer, session="web", title="Run", merged=True, finished_at=40)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(path.stat().st_size, before.st_size)
        view = self.same()

        config.session_path("web").write_text('{"renamed":"api"}')
        self.assertEqual([d.name for d, _ in watch.own_runs("api", view)], ["build", "legacy"])
        self.assertEqual(len(watch.own_runs("api", self.same())), 4)
        config.session_path("api").write_text('{"renamed":"new"}')
        self.same("new")
        path.unlink()
        self.same("new")

    def test_known_peers_need_their_paths_only_for_final_selection(self):
        tasks = [str(self.root / f"task-{i}") for i in range(8)]
        for i, task in enumerate(tasks):
            write(config.RUNS / f"peer-{i}", session="web", task=task,
                  title="Fix", merged=True, finished_at=20 + i)
        resolved, realpath = [], os.path.realpath

        def resolve(path, *args, **kwargs):
            if path in tasks:
                resolved.append(path)
            return realpath(path, *args, **kwargs)

        with patch.object(os.path, "realpath", resolve):
            view = menu.seat_records("api")
        self.assertEqual(set(resolved), set(tasks))
        # A seat's first run can need a path check before we follow its rename.
        self.assertLessEqual(len(resolved), len(tasks) + 1)
        self.assertEqual(transitions.supersession_index(view),
                         transitions.supersession_index(menu.run_records()))
        config.session_path("web").write_text('{"renamed":"api"}')
        self.assertEqual(len(watch.own_runs("api", self.same())), 1 + len(tasks))

    def test_a_rename_during_the_scan_rechecks_smoke_paths_and_new_replacements(self):
        project = self.root / "project"
        project.symlink_to(config.TMP / "smoke-test")
        write(config.RUNS / "a-merge", task=str(project), title="Fix", merged=True, finished_at=30)
        write(config.RUNS / "a-legacy", session="web", state="running")
        write(self.mine, launched_session="api", repo=str(project), state="running")
        self.assertEqual(len(self.same()), 1)
        read = parsed.read

        def advance(path, *args, **kwargs):
            if Path(path) == self.mine / "run.json" and project.is_symlink():
                write(config.RUNS / "new", session="other", title="Fix", merged=True, finished_at=40)
                project.unlink()
                config.session_path("web").write_text('{"renamed":"api"}')
            return read(path, *args, **kwargs)

        with patch.object(parsed, "read", advance):
            self.assertEqual(len(self.same()), 4)
        project.symlink_to(config.TMP / "smoke-test")
        self.assertEqual(len(self.same()), 2)

    def test_fresh_bar_opens_and_holds_only_its_runs_even_beside_a_warm_full_census(self):
        for i in range(80):
            write(config.RUNS / f"peer-{i}", launched_session="web")
        menu.run_records()
        self.assertEqual(menu.seat_tasks("api"), [(0, "moving")])
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            tasks, opened, kept = pool.apply(fresh, (self.root,))
        self.assertEqual(tasks, ["build"])
        self.assertLessEqual(set(opened), {"build"})
        self.assertEqual(kept, [])     # a seat reads its own whole, never keeps it

    def test_a_press_on_its_bar_opens_no_peer_s_run(self):
        write(config.RUNS / "peer", launched_session="web")
        menu.seat_records("api")
        config.save_session(config.load(), "api", "opus", ["opus"])
        with patch.object(orch, "find", return_value={"name": "api"}), \
                patch.object(statusbar, "_tell"), parses() as opened:
            statusbar.press("api", "pause")
        self.assertEqual(watch.seat_read("api")["word"], "paused")
        self.assertNotIn("peer", opened)

    def test_without_sqlite_peers_stay_compact_and_the_full_read_stays_whole(self):
        peer = config.RUNS / "peer"
        write(peer, session="web", merged=True, title="Fix")
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("locked")):
            view = menu.seat_records("api")
        self.assertNotIn("detail", dict(view)[peer])
        self.assertNotIn("peer", retained())
        with parses() as opened:
            self.assertEqual(menu.seat_tasks("api"), [(0, "moving")])
        self.assertNotIn("peer", opened)
        self.assertIn("detail", dict(menu.run_records())[peer])

    def test_bad_cached_summaries_with_matching_stamps_are_discarded(self):
        write(config.RUNS / "replacement", session="web", title="Fix", merged=True, finished_at=30)
        write(config.RUNS / "legacy", session="api", state="running")
        menu.seat_records("api")
        db = menu._SEAT_RECORDS.db
        with db:
            for name, value in db.execute("SELECT name, value FROM seat_records").fetchall():
                stamp, summary = json.loads(value)
                if name == "legacy":
                    summary.clear()
                else:
                    key = "title" if name == "replacement" else "launched_session"
                    summary[key] = [summary[key]]
                db.execute("UPDATE seat_records SET value = ? WHERE name = ?",
                           (json.dumps([stamp, summary]), name))
        menu._SEAT_RECORDS.close()
        menu._SEAT_RECORDS = None
        parsed._KEPT.clear()
        self.same()

    def test_a_stall_after_a_peer_merge_cannot_appear_without_its_replacement(self):
        peer = config.RUNS / "replacement"
        read = parsed.read

        def merge_then_stall(path, *args, **kwargs):
            result = read(path, *args, **kwargs)
            if Path(path) == peer / "run.json":
                write(peer, session="web", title="Fix", merged=True, finished_at=30)
                write(self.mine, session="api", state="stalled", title="Fix", started_at=10)
            return result

        for warm in (False, True):
            write(self.mine, session="api", state="running", title="Fix", started_at=10)
            write(peer, session="web", state="running", title="Fix")
            if warm:
                menu.seat_records("api")
            with patch.object(parsed, "read", merge_then_stall):
                view = menu.seat_records("api")
            for runs in (view, menu.run_records()):
                self.assertEqual(watch.parked_runs(watch.own_runs("api", runs),
                                                   transitions.supersession_index(runs), 40), [])
            self.assertEqual(dict(view)[self.mine]["state"], "running")
            self.assertEqual(record.read_state(self.mine)["state"], "stalled")

    def test_supplied_records_and_a_look_keep_their_snapshot(self):
        with patch.object(record, "seat_runs", side_effect=AssertionError):
            self.assertEqual(menu.seat_tasks("api", []), [])
            with look.one_look():
                runs = menu.run_records()
                write(self.mine, state="pass", launched_session="api")
                self.assertEqual(menu.seat_records("api"), runs)
                self.assertEqual(menu.seat_tasks("api"), [(0, "moving")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
