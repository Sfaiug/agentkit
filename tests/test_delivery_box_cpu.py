"""A supervised check records whole-box CPU separately from direct command use and demand."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import box, config, history, worker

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

    def test_old_schema_upgrade_leaves_previous_rows_null(self):
        history.path().unlink(missing_ok=True)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.CHECKS_SCHEMA)
            for name, kind in history.CHECK_MIGRATIONS:
                if name != "box_cpu_seconds":
                    db.execute(f"ALTER TABLE checks ADD COLUMN {name} {kind}")
            db.execute("INSERT INTO runs (run_id, repo, final_state) VALUES ('fix-api', 'acme', 'pass')")
            db.execute(
                "INSERT INTO checks (run_id, round, kind, tree, command, place, exit, "
                "requested_at, started_at, finished_at, rerun, cpu_seconds, peak_mb) "
                "VALUES ('fix-api', 1, 'done-when', ?, 'old', 'host', 0, 1, 2, 3, 0, 0.25, 12.0)",
                (HEAD,))
            before_cols = {row[1] for row in db.execute("PRAGMA table_info(checks)")}
            self.assertNotIn("box_cpu_seconds", before_cols)

        self.assertTrue(history.check_passed("fix-api", "done-when", HEAD))
        with closing(sqlite3.connect(history.path())) as db:
            self.assertNotIn("box_cpu_seconds", {row[1] for row in db.execute("PRAGMA table_info(checks)")})

        with history.check((self.run_dir, 1, "done-when", HEAD), "new", 10) as ended:
            ended.update(exit=0, cpu_seconds=0.02, peak_mb=10.0, box_cpu_seconds=0.11)

        rows = self.read_checks()
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["cpu_seconds"], rows[0]["peak_mb"], rows[0]["box_cpu_seconds"]),
                         (0.25, 12.0, None))
        self.assertEqual((rows[1]["cpu_seconds"], rows[1]["peak_mb"], rows[1]["box_cpu_seconds"]),
                         (0.02, 10.0, 0.11))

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
        """A worktree root beside a checkout and an out dir holding an earlier box's report."""
        self.tree, self.out = self.root / "acme tree", self.root / "out"
        self.checkout = self.root / "assets/cwd"
        for path, text in ((self.tree / "other/keep", "host"), (self.checkout / "pin", "file"),
                           (self.checkout / "sub/keep", "file"), (self.out / box.PROCESSES, "old"),
                           *((self.root / name, "key") for name in (".ssh/id", "gh/hosts.yml"))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.link = self.root / "link to tree"
        self.link.symlink_to(self.tree)
        self.fds = sorted(os.listdir("/proc/self/fd"))

    def view(self, **kw):
        return box.command(["true"], {**os.environ, **kw.pop("env", {})}, kw.pop("out", self.out), **{
            "cwd": self.checkout, "home_overlay": True, "offline": True, "worktree_view": True, **kw})

    def test_a_worktree_view_shows_the_checkout_alone_under_the_root_and_keeps_the_walls(self):
        self.make_view()
        log, cpu, used, ran = self.root / "view.log", [], {}, []
        env = {**os.environ, "GH_TOKEN": "fixture", "GH_CONFIG_DIR": str(self.root / "gh")}

        def run(*cmd, **kw):
            with patch.object(config, "WT", self.link), log.open("wb") as output:
                code, _, killed = worker.boxed(
                    cmd, 25, env=env, cwd=str(self.checkout), activity=log, output=output,
                    stderr=subprocess.STDOUT, offline=True, worktree_view=True, **kw)
            self.assertEqual([path.name for path in self.tree.iterdir()], ["other"])
            self.assertEqual(sorted(os.listdir("/proc/self/fd")), self.fds)
            return code, killed

        line = """set -eu; test "$(pwd -P)" = "$PWD"; test "$(dirname "$PWD")" = "$1"
            test "$(ls -A "$1")" = "$(basename "$PWD")"
            if touch "$1/nope" || rmdir "$PWD" || echo edit >"$AK_TIMES"; then exit 9; fi
            test "$(cat pin)" = file; printf yes >reply; test "$(cat "$AK_TIMES")" = price
            test -z "${GH_TOKEN:-}"; test ! -s "$GH_CONFIG_DIR/hosts.yml"
            test ! -e "$HOME/.ssh/id"; touch "$HOME/throwaway" /tmp/t; echo t1 >"$AK_RAN" """
        self.assertEqual(run("bash", "-c", line, "bash", str(self.tree.resolve()), cpu=cpu, used=used,
                             ran=ran, frozen_times="price"), (0, False), log.read_text())
        self.assertEqual((ran, len(cpu), "box_cpu_seconds" in used, (self.root / "throwaway").exists(),
                          (self.checkout / "reply").read_text()), (["t1"], 1, True, False, "yes"))
        self.assertEqual(run("sleep", "30", abort=lambda: True), (worker.TIMEOUT, True))

    def test_a_worktree_view_refuses_before_it_changes_anything(self):
        self.make_view()
        inside, gone, moved = self.checkout / "sub", self.root / "gone", self.root / "moved"
        moved.symlink_to(self.root / "gh")
        cases = [(config.Error, Path(root), {}) for root in (
            "/", "/dev", "/proc", "/etc", "/usr", "/run", "/tmp", os.path.relpath(self.tree), gone,
            self.checkout / "pin", self.checkout, self.checkout.parent, inside, self.root, self.out,
            self.root / ".ssh")]
        cases += [(config.Error, self.tree, kw) for kw in (
            {"cwd": gone}, {"out": self.tree / "out"}, {"env": {"HOME": "../home"}},
            {"env": {"HOME": str(inside)}}, {"env": {"XDG_RUNTIME_DIR": str(inside)}},
            {"env": {"XDG_RUNTIME_DIR": str(self.checkout)}}, {"hidden": [inside]},
            {"hidden": [self.checkout.parent]}, {"hidden": [self.tree / "other"]},
            *({key: iter([str(gone)])} for key in ("state", "places", "logins")))]
        cases += [(TypeError, self.tree, {"worktree_view": "yes"}), *(
            (ValueError, self.tree, {key: value}) for key, value in (
                ("offline", False), ("home_overlay", False), ("out", None), ("cwd", None), ("cwd", "")))]
        for error, root, kw in cases:
            with self.subTest(root=root, kw=kw), patch.object(config, "WT", root), \
                    self.assertRaises(error), self.view(**kw):
                pass
        with patch.object(config, "WT", self.link), patch.object(
                box, "_credentials", side_effect=lambda *_a: moved.replace(self.link) and set()), \
                self.assertRaises(config.Error), self.view():
            pass
        self.assertEqual(((self.out / box.PROCESSES).read_text(), gone.exists()), ("old", False))
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), self.fds)

    def test_an_ordinary_box_still_makes_the_state_and_one_shot_places_it_is_given(self):
        self.make_view()
        runtime, place = self.root / "rt", self.root / "one-shot"
        runtime.mkdir()
        with self.view(worktree_view=False, env={"XDG_RUNTIME_DIR": str(runtime)},
                       state=("$XDG_RUNTIME_DIR/s",), places=iter((place,))):
            self.assertTrue((runtime / "s").is_dir() and place.is_dir())


if __name__ == "__main__":
    unittest.main()
