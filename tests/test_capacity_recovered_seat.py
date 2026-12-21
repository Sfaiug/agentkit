"""A seat keeps its recovered worker across a later exclusive SQLite lock."""

from contextlib import closing, contextmanager, ExitStack, nullcontext
import errno
from functools import partial
from itertools import product
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from test_capacity_seat_records import retained, unreadable
from test_run_records_read_once import write
from agentkit import config, menu, parsed, record


@contextmanager
def db_lock(mode):
    with closing(sqlite3.connect(config.STATE / menu.RUN_RECORDS, timeout=0)) as writer:
        writer.execute(f"BEGIN {mode}")
        yield


# What no seat's record is: a cycle, bad JSON, JSON of none, a directory, FIFO, socket or self-link.
BROKEN = (*(partial(Path.write_text, data=text) for text in ('{"renamed":"api"}', '{"renamed":', "null", "[]")),
          Path.mkdir, os.mkfifo, partial(os.mknod, mode=stat.S_IFSOCK | 0o600), lambda path: path.symlink_to(path.name))


def failing(path, call="stat", code=errno.EIO):     # ENXIO is a socket's open too: only the path tells
    real = getattr(owner := os if hasattr(os, call) else config, call)
    return patch.object(owner, call, lambda p, *a, **kw: (_ for _ in ()).throw(OSError(code, "io"))
                        if p in (path, str(path)) else real(p, *a, **kw))


class RecoveredSeat(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        self.stack.callback(self.reset_caches)

    def reset_caches(self, wipe=False):
        for key in ("_RUN_RECORDS", "_SEAT_RECORDS"):
            getattr(menu, key) and getattr(menu, key).close()
            setattr(menu, key, None)
        parsed._KEPT.clear()
        for folder in (config.RUNS, config.STATE) if wipe else ():
            shutil.rmtree(folder)
            folder.mkdir()

    def test_recovered_worker_survives_a_later_exclusive_lock(self):
        for alias, stale, compact_table, first_writer in product(
                (None, "web", "legacy seat"), (None, record._state, record.seat_summary), (False, True), (False, True)):
            with self.subTest(alias=alias, stale=stale, compact=compact_table, writer=first_writer):
                self.reset_caches(wipe=True)
                worker, live, peer, corrupt, uncensused = map(config.RUNS.joinpath, ("build", "live", "peer", "corrupt", "uncensused"))
                owner = {"session": alias} if alias else {"launched_session": "api"}
                alias and config.session_path(alias).write_text('{"renamed":"api"}')
                write(worker, **owner, state="pass", step="executor")
                if stale is not None:
                    (record.read_state(worker, shared=True) if stale is record._state else menu.seat_records("other"))
                    self.assertIsNotNone(parsed.kept(worker / "run.json", stale))
                stale_entries = parsed._KEPT.copy()
                self.reset_caches()
                (config.STATE / menu.RUN_RECORDS).unlink(missing_ok=True)
                write(worker, **owner, state="running", step="executor", title="Fix", branch="ak/fix")
                write(live, launched_session="api", state="running", step="reviewer")
                write(peer, launched_session="other", title="Other", merged=True, finished_at=20)
                if compact_table:
                    menu.seat_records("other")
                menu.run_records()
                write(corrupt, launched_session="other")
                (corrupt / "run.json").write_text("{")
                write(uncensused, launched_session="other", state="running")
                self.reset_caches()
                parsed._KEPT.update(stale_entries)
                expected = [("build", 0, "moving"), ("live", 1, "moving")]
                with (db_lock("IMMEDIATE") if first_writer else nullcontext()), unreadable(worker, peer, uncensused):
                    view = dict(records := menu.seat_records("api"))
                    self.assertEqual([(t.run, *t) for t in menu.seat_tasks("api", records)], expected)
                    self.assertTrue(peer in view and view[peer]["run_id"] == "peer" and "detail" not in view[peer]
                                    and "peer" not in retained() and corrupt not in view and uncensused not in view)
                with db_lock("EXCLUSIVE"), unreadable(worker, peer, uncensused):
                    self.assertEqual(menu.seat_tasks("other"), [])     # a peer's look its summary serves keeps it
                    for (failed, call), code in product([(worker / "run.json", "stat")] + [
                            (config.session_path(alias), c) for c in ("stat", "read_regular") if alias], (errno.EIO, errno.ENXIO)):
                        parsed.forget(failed, config._json)     # read, not kept
                        with failing(failed, call, code):
                            self.assertEqual([t.run for t in menu.seat_tasks("api")], ["live"])
                    tasks, view = menu.seat_tasks("api"), dict(menu.seat_records("api"))
                    self.assertEqual([(t.run, *t) for t in tasks], expected)
                    self.assertTrue(view[worker]["state"] == "running" and "peer" not in retained() and corrupt not in view and uncensused not in view)
                    write(worker, **owner, state="pass", step="reviewer", finished_at=30)
                    self.assertEqual([t.run for t in menu.seat_tasks("api")], ["live"])
                write(worker, **owner, state="running", step="reviewer", title="Fix")
                self.assertEqual([(t.run, *t) for t in menu.seat_tasks("api")], [("build", 1, "moving"), ("live", 1, "moving")])

    def test_replacement_rename_and_removal_discard_the_recovered_worker(self):
        worker, held = config.RUNS / "build", lambda: [(d.name, s["step"]) for d, (_, s) in menu._SEAT_RECORDS.recovered.items()]
        with self.first_recovery():
            self.assertEqual(([t.run for t in menu.seat_tasks("api")], held()), (["build"], [("build", "executor")]))
            with db_lock("EXCLUSIVE"):
                with patch.object(Path, "open", lambda path, *a, **kw: self.fail(path)):     # a stat alone looks: no
                    self.assertEqual([t.run for t in menu.seat_tasks("api")], ["build"])        # open waits on a lease
                self.assertEqual([t.run for t in menu.seat_tasks("api")], ["build"])
                write(worker, launched_session="api", state="pass", step="executor")
                self.assertEqual((menu.seat_tasks("api"), held(), parsed.kept(worker / "run.json", record._state)), ([], [], None))
            # A run link pointed to a peer and back before selection; a read that may pass proves no seat.
            peer, ops, stamp = {"launched_session": "web"}, {"launched_session": "ops"}, parsed._restat(worker / "run.json")
            self.assertEqual(menu._SEAT_RECORDS.confirm([(worker, peer)], set(), {worker: ((), peer)}, "api", ()), ([], set()))
            with failing(config.session_path("ops")):
                self.assertEqual(menu._SEAT_RECORDS.confirm([(worker, ops)], {worker}, {worker: (stamp, ops)}, "ops", ()), ([(worker, ops)], set()))
        with self.first_recovery():
            config.session_path("api").write_text('{"renamed":"web"}')
            self.assertEqual((menu.seat_tasks("api"), held()), ([], []))
            self.assertEqual(([t.run for t in menu.seat_tasks("web")], held()), (["build"], [("build", "executor")]))
        write(worker, launched_session="api", state="running", step="reviewer", title="Fixed")
        self.assertEqual(([t.run for t in menu.seat_tasks("web")], held()), (["build"], []))
        parsed._KEPT.clear()
        record.read_state(worker, shared=True)     # a whole `parsed` keeps without a summary recovers it
        with unreadable(worker), db_lock("EXCLUSIVE"):
            self.assertEqual(([(t.run, *t) for t in menu.seat_tasks("web")], held()), ([("build", 1, "moving")], [("build", "reviewer")]))
        shutil.rmtree(worker)
        self.assertEqual((menu.seat_tasks("web"), held()), ([], []))
        for change, before in product((errno.ENOENT, errno.ELOOP, "another file"), ((), (errno.EIO,), (None,))):
            with self.subTest(change=change, before=before), self.first_recovery():     # its stat's, recovery's or confirmation's
                self.assertEqual([t.run for t in menu.seat_tasks("api")], ["build"])
                with db_lock("EXCLUSIVE"):
                    with patch.object(os, "stat", lambda p, *a, stats=iter((*before, change)), stat=os.stat, **kw: stat(p, *a, **kw)
                                      if p != worker / "run.json" or (e := next(stats, None)) is None else stat(__file__)
                                      if e == "another file" else (_ for _ in ()).throw(OSError(e, "changed"))):
                        self.assertEqual((menu.seat_tasks("api"), held()), ([], []))   # one stat alone sees it so,
                    self.assertEqual((menu.seat_tasks("api"), held()), ([], []))     # then as it was

    def first_recovery(self):
        self.reset_caches(wipe=True)
        write(worker := config.RUNS / "build", launched_session="api", state="running", step="executor")
        menu.run_records()
        parsed._KEPT.clear()
        return unreadable(worker)

    def test_a_rename_under_the_lock_keeps_the_worker_under_its_new_name(self):
        listing, rename = record.run_dirs, partial(config.session_path("api").write_text, '{"renamed":"web"}')
        for last_look, broken in product(("none", "after", "during"), BROKEN):
            with self.subTest(last_look=last_look, broken=broken), self.first_recovery(), ExitStack() as stack:
                self.assertEqual([t.run for t in menu.seat_tasks("api")], ["build"])
                with db_lock("EXCLUSIVE"):
                    with patch.object(record, "run_dirs", lambda: (rename(), listing())[1]) if last_look == "during" else nullcontext():
                        if last_look != "during":
                            rename()
                        if last_look != "none":
                            self.assertEqual(menu.seat_tasks("api"), [])
                    self.assertEqual([t.run for t in menu.seat_tasks("web")], ["build"])
                    broken(web := config.session_path("web"))
                    opening, socket = config.open_regular, web.is_socket()   # metadata fails from the walk's open on,
                    with patch.object(config, "open_regular", lambda p: (p == web and not socket and [   # so only what it
                            stack.enter_context(failing(web, c)) for c in ("stat", "lstat")], opening(p))[1]):   # met tells
                        self.assertEqual((menu.seat_tasks("web"), menu._SEAT_RECORDS.recovered), ([], {}))   # whatever confirming meets

    def test_first_recovery_requires_a_current_receipt_owned_at_final_selection(self):
        worker, api, web = config.RUNS / "build", config.session_path("api"), config.session_path("web")
        rows, snapshot, follow = menu._RunRecords._rows.__func__, menu._SeatRecords.snapshot, config.followed_session

        def change():     # as the census yields its row, during selection, or as confirmation walks
            if case == "replace":
                write(worker, launched_session="api", state="pass")
            elif not os.path.lexists(api):
                case(api) if case in BROKEN else api.write_text('{"renamed":"web"}')
                if seat == "web":
                    stack.enter_context(db_lock("EXCLUSIVE"))
            elif case == "rescan":
                web.write_text('{"renamed":"ops"}')

        for case, when in product(("rename", "rescan", "replace", "locked", *BROKEN), ("census", "select", "confirm")):
            seat = "web" if case in ("rescan", "locked") else "api"
            if seat == "web" and when != "select":     # only selecting twice rescans
                continue
            with self.subTest(case=case, when=when), self.first_recovery(), ExitStack() as stack:
                expected = ["build"] if case == "locked" else []
                with patch.object(menu._RunRecords, "_rows", classmethod(lambda *a: (when == "census" and change() or r for r in rows(*a)))), \
                        patch.object(menu._SeatRecords, "snapshot", lambda *a: when == "select" and change() or snapshot(*a)), \
                        patch.object(config, "followed_session", lambda name: when == "confirm" and change() or follow(name)):
                    records = menu.seat_records(seat)    # an unproven run stays a peer
                self.assertEqual(([t.run for t in menu.seat_tasks(seat, records)], worker in dict(records)), (expected, case != "replace"))
                self.assertEqual(retained(), expected)
                if seat == "web":
                    self.assertEqual(web.exists(), case == "rescan")
                    self.assertEqual([t.run for t in menu.seat_tasks("ops" if web.exists() else "web")], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
