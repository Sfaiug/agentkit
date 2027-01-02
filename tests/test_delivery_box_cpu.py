"""A supervised check records whole-box CPU separately from direct command use and demand."""

from contextlib import closing, nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
import zlib

from fixtures.sandbox import Sandbox
from agentkit import box, config, gate, history, landing_history, record, worker

CHILD = (
    "import hashlib, json, os, resource, sys\n"
    "if len(sys.argv) > 1:\n"
    "    fd = int(sys.argv[1])\n"
    "    while os.read(fd, 1):\n"
    "        pass\n"
    "    os.close(fd)\n"
    "before = resource.getrusage(resource.RUSAGE_SELF)\n"
    "hashlib.pbkdf2_hmac('sha256', b'ak', b'box', 200_000)\n"
    "after = resource.getrusage(resource.RUSAGE_SELF)\n"
    "print(json.dumps({\n"
    "    'work_cpu': (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime),\n"
    "    'total_cpu': after.ru_utime + after.ru_stime,\n"
    "}), flush=True)\n"
)
# Keep write_fd open until os._exit(0) so the child cannot finish before the parent dies, and
# skip Popen.__del__ so the parent never polls or reaps its child before exiting.
ORPHAN = (
    "import os, subprocess, sys\n"
    "read_fd, write_fd = os.pipe()\n"
    f"proc = subprocess.Popen([sys.executable, '-c', {CHILD!r}, str(read_fd)], pass_fds=(read_fd,))\n"
    "os._exit(0)\n"
)
REAPED = f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {CHILD!r}], check=True)\n"
HEAD = "a" * 40


class DeliveryBoxCpu(Sandbox):
    def setUp(self):
        super().setUp()
        self.run_dir = config.RUNS / "fix-api"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        history.start_run("fix-api", repo=self.root / "acme")

    def read_checks(self):
        with closing(sqlite3.connect(history.path())) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT * FROM checks WHERE run_id='fix-api' ORDER BY rowid")]

    def run_boxed(self, script, name, *, wait_seconds=None):
        env = {key: value for key, value in os.environ.items() if key != "AK_HOST_READINGS"}
        if wait_seconds is not None:
            env["AK_HOST_READINGS"] = json.dumps({"cpu_wait_seconds": wait_seconds})
        cpu, activity = [], self.root / f"{name}.log"
        checked = (self.run_dir, 1, "done-when", HEAD)
        with history.check(checked, f"python3 {name}.py", 10) as ended:
            with activity.open("wb") as output:
                code, _, killed = worker.boxed(
                    [sys.executable, "-c", script], 60, env=env, cwd=str(self.root),
                    activity=activity, output=output, stderr=subprocess.STDOUT,
                    cpu=cpu, used=ended)
            ended["exit"] = None if killed else code
        text = activity.read_text()
        self.assertEqual((code, killed), (0, False), text)
        return json.loads(text.strip()), cpu[0][0], self.read_checks()[-1]

    def test_orphan_child_cpu_recorded_separately_from_command_and_demand(self):
        wait_seconds = 60.0
        child, demand, row = self.run_boxed(ORPHAN, "orphan", wait_seconds=wait_seconds)
        self.assertGreater(child["work_cpu"], 0)
        self.assertGreaterEqual(child["total_cpu"], child["work_cpu"])
        self.assertEqual(row["exit"], 0)
        self.assertGreater(row["cpu_seconds"], 0)
        self.assertGreater(row["peak_mb"], 0)
        self.assertIsNotNone(row.get("box_cpu_seconds"))
        self.assertGreater(row["box_cpu_seconds"], row["cpu_seconds"])
        self.assertGreaterEqual(row["box_cpu_seconds"] - row["cpu_seconds"], child["work_cpu"])
        self.assertAlmostEqual(demand - row["box_cpu_seconds"], wait_seconds, places=4)

    def test_reaped_child_cpu_matches_between_command_and_box(self):
        child, demand, row = self.run_boxed(REAPED, "reaped")
        self.assertGreater(child["work_cpu"], 0)
        self.assertEqual(row["exit"], 0)
        self.assertGreaterEqual(row["cpu_seconds"], child["total_cpu"])
        self.assertGreater(row["peak_mb"], 0)
        self.assertIsNotNone(row.get("box_cpu_seconds"))
        self.assertGreaterEqual(row["box_cpu_seconds"], row["cpu_seconds"])
        self.assertAlmostEqual(row["box_cpu_seconds"], row["cpu_seconds"], places=4)
        self.assertGreaterEqual(demand, row["box_cpu_seconds"])

    def test_green_cpu_includes_orphans_for_single_and_split_commands(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / "job.py").write_text(ORPHAN)
        single = "exec python3 -B job.py"
        split = single + " # AK_SHARD"
        took = {}
        with patch.object(gate, "derived_heavy_limit", return_value=2), \
                patch.object(worker, "kill_marked"):
            ok, text = gate.run_done_when(
                [split, single], self.root, self.root / "gate.log", None, heavy=True,
                checked=(self.run_dir, None, "tip", HEAD), took=took)
        self.assertTrue(ok, text)
        gate.checked_green(self.root, took)
        rows = self.read_checks()
        for command, count in ((single, 1), (split, 2)):
            checks = [row for row in rows if row["command"].endswith(command)]
            self.assertEqual(len(checks), count)
            for row in checks:
                self.assertGreater(row["cpu_seconds"], 0)
                self.assertGreater(row["box_cpu_seconds"], row["cpu_seconds"])
            total = sum(row["box_cpu_seconds"] for row in checks)
            self.assertAlmostEqual(took[command][1], total)
            self.assertAlmostEqual(gate.green_cpus(command, self.root) *
                                   gate.green_seconds(command, self.root), total)

    def test_old_schema_upgrade_leaves_previous_rows_null(self):
        history.path().unlink(missing_ok=True)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.CHECKS_SCHEMA)
            for name, kind in history.CHECK_MIGRATIONS:
                if name not in ("box_cpu_seconds", "selected_times", "early_failures",
                                "timings_complete"):
                    db.execute(f"ALTER TABLE checks ADD COLUMN {name} {kind}")
            db.execute("INSERT INTO runs (run_id, repo, final_state) VALUES ('fix-api', 'acme', 'pass')")
            db.execute(
                "INSERT INTO checks (run_id, round, kind, tree, command, place, exit, "
                "requested_at, started_at, finished_at, rerun, cpu_seconds, peak_mb) "
                "VALUES ('fix-api', 1, 'done-when', ?, 'old', 'host', 0, 1, 2, 3, 0, 0.25, 12.0)",
                (HEAD,))
            before_cols = {row[1] for row in db.execute("PRAGMA table_info(checks)")}
            self.assertNotIn("box_cpu_seconds", before_cols)
            self.assertNotIn("selected_times", before_cols)
            self.assertNotIn("early_failures", before_cols)
            self.assertNotIn("timings_complete", before_cols)

        self.assertTrue(history.check_passed("fix-api", "done-when", HEAD))
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(before_cols, {row[1] for row in db.execute("PRAGMA table_info(checks)")})

        with history.check((self.run_dir, 1, "chosen", HEAD), "new", 10) as ended:
            ended.update(exit=0, cpu_seconds=0.02, peak_mb=10.0, box_cpu_seconds=0.11,
                         selected={"./café::β": 0, "café::α": 1.234567})

        rows = self.read_checks()
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["cpu_seconds"], rows[0]["peak_mb"], rows[0]["box_cpu_seconds"]),
                         (0.25, 12.0, None))
        self.assertEqual((rows[1]["cpu_seconds"], rows[1]["peak_mb"], rows[1]["box_cpu_seconds"]),
                         (0.02, 10.0, 0.11))
        self.assertIsNone(rows[0]["selected_times"])
        self.assertIsNone(rows[0]["early_failures"])
        self.assertIsNone(rows[1]["early_failures"])
        self.assertEqual([row["timings_complete"] for row in rows], [None, None])
        self.assertEqual(zlib.decompress(rows[1]["selected_times"]),
                         '{"./café::β":0,"café::α":1.234567}'.encode())

    def test_early_failures_bounds_guards_and_errors(self):
        with history.check((self.run_dir, None, "tip", HEAD), "suite", 10, narrow=True) as ended:
            ended.update(exit=2, early_failures=["b", "a", "b"])
        self.assertEqual(self.read_checks()[-1]["early_failures"],
                         json.dumps(landing_history._digests(["a", "b"]), separators=(",", ":")))

        max_fit = (landing_history._PAYLOAD_BYTES - 1) // 67
        wide = "é" * (landing_history._TEST_BYTES // 2)
        for names, kept in (
                ([f"t{i}" for i in range(max_fit)], True),
                ([f"t{i}" for i in range(max_fit + 1)], False),
                (["a"] * landing_history._ALERT_ITEMS, True),
                (["a"] * (landing_history._ALERT_ITEMS + 1), False),
                ([wide], True), ([wide + "a"], False)):
            with history.check((self.run_dir, None, "tip", HEAD), "suite", 10, narrow=True) as ended:
                ended.update(exit=1, early_failures=names)
            self.assertEqual(self.read_checks()[-1]["early_failures"] is not None, kept, len(names))

        for kind, code, options in (
                ("landing", 1, {"narrow": True}), ("chosen", 1, {"narrow": True}),
                ("tip", 1, {}), ("tip", 1, {"narrow": True, "changes": True}),
                ("tip", 0, {"narrow": True}), ("tip", None, {"narrow": True}),
                ("tip", True, {"narrow": True}), ("tip", gate.SUITE_BUSY, {"narrow": True}),
                ("tip", worker.TIMEOUT, {"narrow": True}), ("tip", 143, {"narrow": True})):
            with history.check((self.run_dir, None, kind, HEAD), "suite", 10, **options) as ended:
                ended.update(exit=code, early_failures=["a"])
            self.assertIsNone(self.read_checks()[-1]["early_failures"])

        for invalid in (None, [], (), "a", {"a"}, [""], [" "], ["a\0b"], ["\ud800"], [1]):
            with history.check((self.run_dir, None, "tip", HEAD), "suite", 10, narrow=True) as ended:
                ended.update(exit=1, early_failures=invalid)
            self.assertIsNone(self.read_checks()[-1]["early_failures"])

        for failure in (RuntimeError, record.StopRequested, KeyboardInterrupt):
            expected = nullcontext() if failure is RuntimeError else self.assertRaises(failure)
            with patch.object(landing_history, "_digests", side_effect=failure), expected:
                with history.check((self.run_dir, None, "tip", HEAD), "suite", 10, "host",
                                   narrow=True) as ended:
                    ended.update(exit=1, cpu_seconds=2, early_failures=["a"])
            row = self.read_checks()[-1]
            self.assertEqual((row["exit"], row["cpu_seconds"], row["early_failures"]), (1, 2, None))
            self.assertIsNotNone(row["finished_at"])
            self.assertIsNotNone(ended["check"])

        with history.check((config.RUNS / "missing", None, "tip", HEAD), "suite", 10,
                           narrow=True) as ended:
            ended.update(exit=1, early_failures=["a"])
        self.assertIsNone(ended.get("check"))

    def test_selected_times_must_fit_whole_before_compression(self):
        from agentkit import verification_selection
        name = "é" * ((verification_selection.RECEIPT - len('{"":1}')) // 2)
        for label in (name, name + "a"):
            with history.check((self.run_dir, 1, "chosen", HEAD), "suite", 10) as ended:
                ended.update(exit=0, selected={label: 1})
        full, over = self.read_checks()
        self.assertEqual(json.loads(zlib.decompress(full["selected_times"])), {name: 1})
        self.assertIsNone(over["selected_times"])

    def test_only_successful_ordinary_chosen_checks_keep_valid_times(self):
        for kind, code, options in (("chosen-rest", 0, {}), ("chosen", 1, {}), ("chosen", None, {}),
                                    ("chosen", False, {}), ("chosen", 0, {"narrow": True}),
                                    ("chosen", 0, {"changes": True})):
            with history.check((self.run_dir, 1, kind, HEAD), "suite", 10, **options) as ended:
                ended.update(exit=code, selected={"a": 1})
        for invalid in (None, [], {}, {"a": 0}, {1: 2}, {"": 1}, {"a b": 1}, {"a\0": 1},
                        {"\ufffd": 1}, {"\ud800": 1}, {"a": True}, {"a": "2"}, {"a": -1, "b": 2},
                        {"a": float("inf")}, {"a": float("nan")}, {"a": 1e308, "b": 1e308}):
            with history.check((self.run_dir, 1, "chosen", HEAD), "suite", 10) as ended:
                ended.update(exit=0, selected=invalid)
        for row in self.read_checks():
            self.assertIsNone(row["selected_times"])

    def test_encoding_failure_or_stop_still_finishes_the_same_check(self):
        for number, failure in enumerate((RuntimeError, record.StopRequested, KeyboardInterrupt), 1):
            expected = nullcontext() if failure is RuntimeError else self.assertRaises(failure)
            with patch.object(zlib, "compress", side_effect=failure), expected:
                with history.check((self.run_dir, 1, "chosen", HEAD), "suite", 10, "host") as ended:
                    ended.update(exit=0, selected={"a": 1}, cpu_seconds=2)
            row = self.read_checks()[-1]
            self.assertEqual((row["exit"], row["cpu_seconds"], row["selected_times"]), (0, 2, None))
            self.assertIsNotNone(row["finished_at"])
            self.assertEqual(ended["check"], (number, row["started_at"], row["finished_at"],
                                              "fix-api", 1, "chosen", HEAD, "suite", "host"))

    def test_old_report_and_unknown_usage_leave_box_cpu_null(self):
        old_out = self.root / "old-report"
        old_out.mkdir()
        (old_out / box.PROCESSES).write_text(json.dumps({
            "returncode": 0, "processes": [], "cpu_seconds": 0.9,
            "used": {"cpu_seconds": 0.2, "peak_mb": 14.5},
        }))
        self.assertEqual(box.cpu_seconds(old_out), 0.9)
        self.assertEqual(box.used(old_out), {"cpu_seconds": 0.2, "peak_mb": 14.5})
        with history.check((self.run_dir, 1, "done-when", HEAD), "old-report", 10) as ended:
            ended.update(box.used(old_out))
            ended["exit"] = 0

        no_used = self.root / "no-used"
        no_used.mkdir()
        (no_used / box.PROCESSES).write_text(json.dumps({"returncode": 127, "processes": []}))
        null_used = self.root / "null-used"
        null_used.mkdir()
        (null_used / box.PROCESSES).write_text(json.dumps({"returncode": 0, "used": None}))
        self.assertEqual(box.used(no_used), {})
        self.assertEqual(box.used(null_used), {})
        self.assertEqual(box.used(self.root / "missing-report"), {})
        with history.check((self.run_dir, 1, "done-when", HEAD), "failed-launch", 10) as ended:
            ended.update(box.used(no_used))
            ended["exit"] = 127

        with history.check((self.run_dir, 1, "done-when", HEAD), "helper-check", 10,
                           place="helper") as ended:
            ended["exit"] = 0

        rows = self.read_checks()
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[0]["cpu_seconds"], rows[0]["peak_mb"], rows[0]["box_cpu_seconds"]),
                         (0.2, 14.5, None))
        for row in rows[1:]:
            self.assertEqual((row["cpu_seconds"], row["peak_mb"], row["box_cpu_seconds"]),
                             (None, None, None))

    def make_view(self):
        """A worktree root beside a checkout, with an earlier box's report in every out dir."""
        self.tree, self.other, self.checkout, self.inside, self.out, self.gone, self.link = (
            self.root / name for name in ("acme tree", "acme tree/other", "assets/cwd",
                                          "assets/cwd/sub", "out", "gone", "link"))
        self.outs = self.out, self.other, self.inside, self.checkout, self.checkout.parent
        for path in (self.root / ".ssh/hosts.yml", self.root / "gh/hosts.yml", self.checkout / "pin", *(
                out / name for out in self.outs for name in ("hosts.yml", "keep", box.PROCESSES))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("old")
        self.link.symlink_to(self.tree)
        self.enterContext(patch.object(config, "WT", self.link))
        self.fds = os.listdir("/proc/self/fd")

    def view(self, *, env={}, **kw):
        given = {"cwd": self.checkout, "out_dir": self.out, "home_overlay": True, "offline": True}
        with box.command(["true"], {**os.environ, **env}, **{**given, "worktree_view": True, **kw}):
            pass

    def check(self, *cmd, env={}, **kw):
        kw = {"cwd": str(self.checkout), "offline": True, "worktree_view": True, **kw}
        with (log := self.root / "log").open("wb") as output:
            code, _, killed = worker.boxed(cmd, 25, env={**os.environ, **env}, activity=log,
                                           output=output, stderr=subprocess.STDOUT, **kw)
        self.assertEqual((os.listdir(self.tree), (self.other / "keep").read_text(),
                          os.listdir("/proc/self/fd")), (["other"], "old", self.fds))
        return code, killed

    def test_a_worktree_view_shows_the_checkout_alone_under_the_root_and_keeps_the_walls(self):
        self.make_view()
        cpu, used, ran, git = [], {}, [], self.checkout.parent / "git"
        subprocess.run(["git", "init", "-q", "--separate-git-dir", git, self.checkout], check=True)
        (self.checkout / ".git").write_text("gitdir: ../git\n")
        line = """set -eu; test "$(pwd -P)" = "$PWD"; test "$(dirname "$PWD")" = "$1"
            test "$(ls -A "$1")" = "$(basename "$PWD")"; test "$(git rev-parse --git-dir)" = "$2"
            if touch "$1/nope" || rmdir "$PWD" || echo edit >"$AK_TIMES"; then exit 9; fi
            test "$(cat pin)" = old; printf yes >reply; test "$(cat "$AK_TIMES")" = price
            test -z "${GH_TOKEN:-}"; test ! -s "$GH_CONFIG_DIR/hosts.yml"; test ! -e ~/.ssh/hosts.yml
            touch ~/throwaway /tmp/t "$TMPDIR/v"; echo t1 >"$AK_RAN" """
        self.assertEqual(self.check(
            "bash", "-c", line, "bash", str(self.tree.resolve()), str(git.resolve()), cpu=cpu,
            env={"GH_TOKEN": "fixture", "GH_CONFIG_DIR": str(self.root / "gh")}, used=used, ran=ran,
            frozen_times="price"), (0, False), (self.root / "log").read_text())
        self.assertEqual((ran, len(cpu), "box_cpu_seconds" in used, (self.root / "throwaway").exists(),
                          (self.checkout / "reply").read_text()), (["t1"], 1, True, False, "yes"))
        self.assertEqual(self.check("sleep", "30", abort=lambda: True), (worker.TIMEOUT, True))

    def test_a_worktree_view_refuses_and_keeps_the_earlier_report(self):
        self.make_view()
        file, linked, own = self.checkout / "pin", self.root / "linked", box._own
        linked.mkdir()
        (linked / ".git").symlink_to(self.gone)
        for error, key, *values in (
                (config.Error, "WT", *map(Path, (
                    "/", "/dev", "/proc", "/sys", "/etc", "/usr", "/run", "/tmp", "/var/tmp",
                    os.path.relpath(self.tree), self.gone, linked / ".git", file, file / "..",
                    self.root, self.root / ".ssh", *self.outs[2:]))),
                (config.Error, "cwd", self.gone, file / "..", linked),
                (config.Error, "env", {"HOME": "../home"}, {"XDG_RUNTIME_DIR": str(self.inside)}, *(
                    {name: str(path)} for name in ("HOME", "GH_CONFIG_DIR")
                    for path in (self.inside, self.other))),
                (config.Error, "REPO", self.tree, self.other),
                (config.Error, "out_dir", self.gone, file, *self.outs[1:]),
                (config.Error, "hidden", *([path] for path in self.outs[1:])),
                # One path is there to read, the next raises OSError.
                *((config.Error, key, map(os.readlink, (self.link, self.gone))) for key in ("state", "logins")),
                (config.Error, "places", iter([self.gone])), (TypeError, "worktree_view", "yes"),
                *((ValueError, key, None, False, "") for key in ("cwd", "out_dir", "offline", "home_overlay"))):
            for value in values:
                kw = {} if key.isupper() else {key: value}
                named = ("WT", self.link) if kw else (key, value)
                with self.subTest(key=key, value=value), patch.object(config, *named):
                    self.assertRaises(error, self.view, **kw)
                    if key in ("WT", "cwd", "env", "REPO", "offline", "worktree_view"):
                        self.assertRaises(error, self.check, "touch", "ran", **kw)
        for path in (self.tree, self.checkout, self.link):
            with self.subTest(moved=path), patch.object(box, "_own", lambda *args: (
                    path.rename(f"{path} moved"), path.mkdir(), own(*args))[-1]):
                self.assertRaises(config.Error, self.view)
        self.assertEqual([path.read_text() for path in self.root.rglob(box.PROCESSES)], ["old"] * 5)
        self.assertEqual((os.listdir("/proc/self/fd"), self.gone.exists(),
                          [*self.root.rglob("ran")]), (self.fds, False, []))

    def test_an_ordinary_box_needs_no_root_and_makes_the_state_and_one_shot_places_it_is_given(self):
        self.make_view()
        with patch.object(config, "WT", self.gone):
            self.assertEqual(self.check("test", "-e", "pin", worktree_view=False), (0, False))
        self.view(worktree_view=False, state=("$HOME/state",), places=iter((self.gone,)))
        self.assertTrue((self.root / "state").is_dir() and self.gone.is_dir())


if __name__ == "__main__":
    unittest.main()
