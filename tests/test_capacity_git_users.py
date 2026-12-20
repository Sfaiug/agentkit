"""Git housekeeping protects every current writer as a whole read of each record did, from compact
records each opened again only once its file changed, however many repositories it decides."""

from contextlib import nullcontext
from itertools import product
import json, os, subprocess, sys, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.clock import Clock
from fixtures.sandbox import Sandbox, parses
from agentkit import config, gc, gitcall, host, orch, pack_index, parsed, proc_snapshot, record

LIVE = {"boot": "b", "ticks": 7, "started_at": 500.0}
EARLIER = {"boot": "b", "ticks": 3, "started_at": 300.0}


class GitUsers(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        self.ns = 1 << 62           # long after every file written: each vouches for its parse
        clock = Clock(time.sleep)
        clock.time_ns = lambda: self.ns
        self.stack.enter_context(patch.object(parsed, "time", clock))
        self.table = {}             # pid: its identity, None where it cannot be read
        for name, fake in (("alive", self.table.__contains__), ("proc_stat", lambda pid: None),
                           ("process_identity", self.table.get)):
            self.stack.enter_context(patch.object(host, name, fake))
        self.stack.enter_context(patch.object(gc, "own_process_dirs", list))

    def user(self, name, repo=None, **state):
        """`name`'s record replaced whole, as ak writes one, naming its checkouts."""
        checkout = self.root / "code" / (repo or name)
        (checkout / ".git").mkdir(parents=True, exist_ok=True)
        (config.RUNS / name).mkdir(exist_ok=True)
        new = config.RUNS / name / "run.new"
        new.write_text(json.dumps({"repo": str(checkout), "worktree": str(config.WT / name), **state}))
        return new.replace(config.RUNS / name / "run.json")

    def lander(self, **state):
        (config.RUNS / "acme-line.passes").write_text(json.dumps(state))

    def checkouts(self, *names):
        return {path for name in names for path in (str(self.root / "code" / name), str(config.WT / name))}

    def look(self):
        with parses() as opened:
            paths = gc.git_busy_paths()
        return paths, opened

    def same_stamp_but_inode(self, name, **state):
        """`name`'s record replaced by one of its size, its mtime set back."""
        before = (config.RUNS / name / "run.json").stat()
        os.utime(self.user(name, **state), ns=(before.st_atime_ns, before.st_mtime_ns))
        after = (config.RUNS / name / "run.json").stat()
        self.assertEqual((after.st_mtime_ns, after.st_size), (before.st_mtime_ns, before.st_size))
        self.assertNotEqual(after.st_ino, before.st_ino)

    def test_each_look_protects_todays_writers_reopening_only_changed_records(self):
        self.table.update({101: LIVE, 102: LIVE, 103: None, 105: LIVE})
        self.user("live", pid=101, process_identity=LIVE)
        self.user("reused", pid=102, process_identity=EARLIER)
        self.user("unknown", pid=103, process_identity=EARLIER)
        self.user("malformed", pid=104, process_identity="unreadable")
        self.user("legacy", pid=105, started_at=100.0)    # before its pid's process began
        self.user("landing", state="pass", pid=106, process_identity=EARLIER,
                  waiting_on={"line": "acme-line", "joined": 1, "land": {"sha": "abc"}})
        self.user("gone", state="pass", pid=109, process_identity=LIVE)
        self.lander(pid=101, process_identity=LIVE)
        names = ["gone", "landing", "legacy", "live", "malformed", "reused", "unknown"]
        self.assertEqual(self.look(), (self.checkouts("live", "unknown", "malformed", "landing"), names))

        # The lander and the process table change, no record does.
        self.lander(pid=106)
        self.table[102] = EARLIER
        self.assertEqual(self.look(), (self.checkouts("live", "unknown", "malformed", "reused"), []))

        self.same_stamp_but_inode("gone", state="pass", pid=101, process_identity=LIVE)
        (config.RUNS / "live" / "run.json").unlink()
        (config.RUNS / "malformed" / "run.json").write_text("{")
        self.assertEqual(self.look(), (self.checkouts("unknown", "reused", "gone"), ["gone", "malformed"]))

        # A record changed within the second vouches for no parse until it is a second old.
        changed = self.user("gone", state="pass", pid=101, process_identity=LIVE).stat().st_ctime_ns
        for at, opened in ((changed, ["gone"]), (changed, ["gone"]),
                           (changed + parsed.FRESH, ["gone"]), (changed + parsed.FRESH, [])):
            self.ns = at
            self.assertEqual(self.look(), (self.checkouts("unknown", "reused", "gone"), opened))
        self.assertEqual({reader for _, reader in parsed._KEPT}, {record._git_user})

    @patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread"))
    def test_every_readable_writer_survives_discovery_and_locked_rechecks(self, _start):
        self.table[101] = LIVE
        path = self.user("deep", pid=101, process_identity=LIVE, nested=0)
        text = path.read_text()

        def nested(depth):
            path.write_text(text.replace('"nested": 0', '"nested": ' + "[" * depth + "0" + "]" * depth))
            parsed._KEPT.clear()

        low, high = 1, 1 << 16
        while low + 1 < high:   # low, the deepest receipt a direct read takes
            middle = (low + high) // 2
            nested(middle)
            low, high = (middle, high) if record.read_state(path.parent) else (low, middle)
        # Another caller's extra frame must not make a valid writer disappear.
        expected = self.checkouts("deep")
        for depth, fresh in product((high, low, low - 1), (False, True)):
            nested(depth)
            self.assertEqual(bool(record.read_state(path.parent)), depth <= low, depth)
            self.ns = path.stat().st_ctime_ns if fresh else 1 << 62
            with parses() as opened:
                self.assertTrue(record.git_users(), depth)
                self.ns = 1 << 62
                self.assertEqual(gc.git_busy_paths(), expected, depth)
                self.assertEqual(gc.git_busy_paths(), expected, depth)
            self.assertEqual(opened, ["deep"] * (2 if fresh else 1))

    def test_deep_metadata_must_still_be_valid_json(self):
        self.table[101] = LIVE
        path = self.user("deep", pid=101, process_identity=LIVE)
        depth = 1 << 14
        start = '{"metadata": ' + '{"items": [' * depth
        end = ']}' * depth + ', ' + path.read_text()[1:]
        valid = start + '0, {}, [], "]}"' + end
        path.write_text(valid)
        self.assertEqual(gc.git_busy_paths(), self.checkouts("deep"))
        for broken in ('0,', '0 1', '{"x" 1}', '{1: 2}', '0}'):
            path.write_text(start + broken + end)
            self.assertEqual(gc.git_busy_paths(), set(), broken)
        path.write_text(valid + "0")
        self.assertEqual(gc.git_busy_paths(), set())

    def test_a_damaged_wait_holds_only_its_own_checkouts_and_keeps_only_its_truth(self):
        self.user("idle")
        for wait in ([{"report": "acme " * 1000}], {"line": ["acme"]}):
            path = self.user("restored", state="pass", waiting_on=wait)
            self.assertEqual(gc.git_busy_paths(), self.checkouts("restored"))
            self.assertIs(parsed.kept(path, record._git_user)[1]["line"], True)

    def test_restored_record_protects_each_usable_path_even_with_an_unreadable_lander(self):
        self.table[101] = LIVE
        self.user("idle")
        path = self.user("restored")
        fields = json.loads(path.read_text())
        depth = 1 << 14
        metadata = '{"metadata":' + "[" * depth + "0" + "]" * depth
        (config.RUNS / "acme-line.passes").write_text(metadata + "}")
        for update, expected in (
                ({"repo": {"path": "acme"}, "pid": 101}, {fields["worktree"]}),
                ({"worktree": ["acme"], "pid": 101}, {fields["repo"]}),
                ({"worktree": 7, "pid": 101}, {fields["repo"]}),
                ({"waiting_on": {"line": "acme-line"}}, self.checkouts("restored"))):
            path.write_text(metadata + "," + json.dumps({**fields, **update})[1:])
            self.assertEqual(gc.git_busy_paths(), expected, update)

    def test_housekeeping_rechecks_each_repository_opening_each_unchanged_record_once(self):
        self.table[101] = LIVE
        self.user("alpha")
        self.user("bravo", pid=109, process_identity=LIVE)
        self.user("charlie", state="pass", waiting_on={"line": "acme-line"})
        for n in range(4):
            self.user(f"older-{n}", repo="alpha", state="pass")
        self.lander(pid=109)
        # A whole record another reader keeps stays as it was.
        whole = record.read_state(config.RUNS / "charlie", shared=True)

        def collect(argv, **_kw):
            if Path(argv[2]).name == "alpha":
                self.same_stamp_but_inode("bravo", pid=101, process_identity=LIVE)
                self.lander(pid=101, process_identity=LIVE)
            return subprocess.CompletedProcess(argv, 0)

        logs = []
        orch.sessions.reset_mock()
        with patch.object(orch, "checkouts", return_value=[]), \
                patch.object(orch, "git_dirs", lambda repo: (repo / ".git", False)), \
                patch.object(orch, "git_in", lambda repo, *_: (0, b"worktree " + os.fsencode(repo) + b"\0")), \
                patch.object(gitcall, "no_auto_gc"), patch.object(pack_index, "bootstrap"), \
                patch.object(gitcall, "repository_lock", lambda *_a, **_kw: nullcontext()), \
                patch.object(subprocess, "run", side_effect=collect), \
                patch.object(proc_snapshot, "collect", wraps=proc_snapshot.collect) as snapshots, \
                parses() as opened:
            gc.git_housekeeping(logs.append)
        self.assertEqual(logs, [f"git gc: {self.root / 'code' / 'alpha'}"])
        self.assertEqual(opened, ["alpha", "bravo", "charlie", *(f"older-{n}" for n in range(4)), "bravo"])
        self.assertEqual((orch.sessions.call_count, snapshots.call_count), (4, 3))
        self.assertIs(parsed.kept(config.RUNS / "charlie" / "run.json", record._state)[1], whole)


if __name__ == "__main__":
    unittest.main()
