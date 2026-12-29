"""`ak run status <id>` shows one run and marks its ending looked at.

An ending is news until somebody has looked at it: a failed run reads `needs you` in the
listing until it is opened by id, and from then on it reads `done`, so one failure never asks
twice.  The look itself still shows the run as it found it, and a second look keeps the first
one's mark.  An error whose retry is scheduled is still working, so looking at it cancels
nothing, and an id with no run is refused before anything is shown.  Black-box: the program
`AK_BIN` names runs from outside through tests/fixtures/akbin.py, on run records written under
HOME.
"""

import fcntl
import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from fixtures.akseat import Seat

LOOKED = "recovery_acknowledged_at"


class OneRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.runs = cls.home.path / ".agentkit/runs"
        # an error's retry is the tick's only while the seat that launched it is still there
        Seat(cls.home, "acme", alive=False)
        cls.failed = cls.ended("fix-api", state="fail", verdict="FAIL")
        cls.passed = cls.ended("add-beta", state="pass", verdict="PASS", no_merge=True)
        cls.retrying = cls.ended("ship-gamma", state="error", error="git fetch failed",
                                 error_retry_at=time.time() + 3600, launched_session="acme")

    @classmethod
    def ended(cls, slug, **fields):
        run_id = f"20261020-0900-{slug}"
        finished = time.time() - 600
        cls.home.write(f".agentkit/runs/{run_id}/run.json", {
            "run_id": run_id, "title": slug, "executor": "opus", "reviewer": "astra",
            "rounds": 3, "started_at": finished - 1800, "finished_at": finished, **fields})
        return run_id

    def status(self, *args, env=None):
        done = self.home.ak("run", "status", *args, env=env)
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def record(self, run_id):
        return json.loads((self.runs / run_id / "run.json").read_text())

    def row(self, out, run_id):
        rows = [line for line in out.splitlines() if line.startswith(run_id)]
        self.assertEqual(len(rows), 1, out)
        return rows[0]

    def test_a_failed_run_looked_at_by_id_is_shown_as_found_and_then_listed_done(self):
        self.assertIn("! needs you", self.row(self.status(), self.failed))
        self.assertNotIn(LOOKED, self.record(self.failed))
        out = self.status(self.failed)
        self.assertIn("! needs you", self.row(out, self.failed))
        folder = self.runs / self.failed
        for line in (f"  result: {folder}/result.md", f"  record: {folder}/run.json"):
            self.assertIn(line, out.splitlines())
        self.assertIsInstance(self.record(self.failed)[LOOKED], (int, float))
        self.assertIn("✓ done", self.row(self.status(), self.failed))

    def test_a_busy_run_is_shown_without_acknowledging_or_reaping_it(self):
        run_id = self.ended("busy-api", state="fail", verdict="FAIL",
                            launched_session="acme", handback_pending=True)
        self.home.write(".agentkit/jobs/acme/job.json", {
            "job_id": "acme", "seat": "acme",
            "tasks": [{"name": "api.md", "state": "running", "run_id": run_id}]})
        before = self.record(run_id)
        seat = {"AGENTKIT_SESSION": "acme"}
        with (self.runs / run_id / "recovery.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            listed = self.status(env=seat)
            self.assertIn("job acme: 1 failed", listed)
            self.assertIn("! needs you", self.row(listed, run_id))
            self.assertIn("! needs you", self.row(self.status(run_id, env=seat), run_id))
            self.assertEqual(self.record(run_id), before)
        self.assertIn("! needs you", self.row(self.status(run_id, env=seat), run_id))
        after = self.record(run_id)
        self.assertIn(LOOKED, after)
        self.assertIn("tree_stopped", after)
        self.assertIn("handed_back", after)

    def test_a_review_cap_too_long_for_decimal_still_shows_paths_and_the_next_round(self):
        worktree = self.home.path / ".agentkit/wt/fix-cap"
        worktree.mkdir(parents=True)
        run_id = self.ended("fix-cap", state="fail", verdict="FAIL", worktree=str(worktree),
                            rounds=1, round_summaries=[{"verdict": "FAIL"}],
                            policy={"review_rounds": hex(10 ** 640)}, tree_stopped=[None, None])
        folder = self.runs / run_id
        for view in ((), ("--plain",)):
            with self.subTest(view=view):
                done = self.home.ak("run", "status", run_id, *view, env={"PYTHONINTMAXSTRDIGITS": "640"})
                self.assertEqual(done.code, 0, done.err)
                self.assertIn(f"  result: {folder}/result.md", done.out)
                self.assertIn(f"  continue: ak run resume {run_id} --rounds 2", done.out.splitlines())

    def test_a_passed_run_is_marked_by_its_first_look_even_as_json(self):
        self.assertNotIn(LOOKED, self.record(self.passed))
        shown = json.loads(self.status(self.passed, "--json"))
        self.assertEqual([entry["run_id"] for entry in shown], [self.passed])
        first = self.record(self.passed)[LOOKED]
        self.status(self.passed)
        self.assertEqual(self.record(self.passed)[LOOKED], first)

    def test_looking_at_a_scheduled_retry_cancels_nothing(self):
        before = self.record(self.retrying)["error_retry_at"]
        self.assertIn("○ waiting", self.row(self.status(self.retrying), self.retrying))
        after = self.record(self.retrying)
        self.assertNotIn(LOOKED, after)
        self.assertEqual(after.get("error_retry_at"), before)

    def test_a_waiting_run_is_readable_with_a_read_only_recovery_lock(self):
        run_id = self.ended("wait-api", state="waiting", verdict="PASS", waiting_on={"ref": "main"})
        (self.runs / run_id / "recovery.lock").touch(mode=0o444)
        shown, = json.loads(self.status(run_id, "--json"))
        self.assertEqual((shown["run_id"], shown["state"]), (run_id, "waiting"))

    def test_a_failed_run_is_still_shown_when_the_look_cannot_be_saved(self):
        run_id = self.ended("full-disk", state="fail", verdict="FAIL", tree_stopped=[None, None])
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                done = self.home.run("sh", "-c", 'ulimit -f 0 && exec "$0" run status "$@"',
                                     self.home.program, run_id, *args)
                self.assertEqual(done.code, 0, done.err)
                if args:
                    shown, = json.loads(done.out)
                    self.assertEqual((shown["run_id"], shown["state"]), (run_id, "fail"))
                else:
                    self.assertIn("! needs you", self.row(done.out, run_id))
                self.assertNotIn(LOOKED, self.record(run_id))

    def test_a_look_that_marks_nothing_shows_a_run_whose_directory_it_cannot_list(self):
        # looked at and swept already: neither the look nor the reap has anything to write
        run_id = self.ended("seen-delta", state="fail", verdict="FAIL", tree_stopped=[None, None],
                            **{LOOKED: time.time()})
        folder = self.runs / run_id
        folder.chmod(0o311)
        self.addCleanup(folder.chmod, 0o755)
        out = self.status(run_id)
        row = self.row(out, run_id)
        for shown in ("✓ done", "opus/astra", "round 0/3"):
            self.assertIn(shown, row)

    def test_an_id_with_no_run_is_refused_before_anything_is_shown(self):
        done = self.home.ak("run", "status", "20261020-0900-nosuch")
        self.assertEqual((done.code, done.out), (2, ""))
        self.assertEqual(done.err, f"ak run: no such run: 20261020-0900-nosuch "
                                   f"(looked in {self.runs})\n")

    def test_report_when_host_settings_unreadable(self):
        with Home() as home:
            runs = home.path / ".agentkit/runs"
            valid_config = (home.path / ".agentkit/config.toml").read_text()

            def failed_review(slug, *, policy=None, **extra):
                run_id = f"20261020-0900-{slug}"
                finished = time.time() - 600
                worktree = home.path / ".agentkit/wt" / run_id
                worktree.mkdir(parents=True)
                home.write(f".agentkit/runs/{run_id}/result.md", "VERDICT: FAIL\n")
                fields = {"policy": policy} if policy is not None else {}
                home.write(f".agentkit/runs/{run_id}/run.json", {
                    "run_id": run_id, "title": slug, "executor": "opus", "reviewer": "astra",
                    "state": "fail", "verdict": "FAIL", "rounds": 1,
                    "round_summaries": [{"round": 1, "verdict": "FAIL", "finding_count": 1}],
                    "worktree": str(worktree), "tree_stopped": [None, None],
                    "started_at": finished - 1800, "finished_at": finished, **fields, **extra})
                return run_id

            cases = [
                (failed_review("saved-table", policy={"review_rounds": 3}), False, True),
                (failed_review("saved-plain", policy={"review_rounds": 3}), True, True),
                (failed_review("legacy-table"), False, False),
                (failed_review("legacy-plain",
                               error="https://github.com/acme/killed-jobs/pull/7 is closed, not open"),
                 True, False),
            ]
            no_review = failed_review(
                "checks-only", policy={"review_rounds": 0}, reviewer=None, round_summaries=[],
                review={"no_review": True, "verdict": "FAIL", "returncode": 0, "done_when": False})
            no_review_file = runs / no_review / "run.json"
            no_review_data = json.loads(no_review_file.read_text())
            no_review_data.pop("tree_stopped", None)
            no_review_file.write_text(json.dumps(no_review_data))
            home.write(".agentkit/config.toml", "workers = [\n")

            for run_id, plain, has_saved in cases:
                with self.subTest(config="unreadable", run_id=run_id, plain=plain):
                    done = home.ak("run", "status", run_id, *(["--plain"] if plain else []))
                    self.assertEqual(done.code, 0, done.err)
                    lines = done.out.splitlines()
                    self.assertTrue(lines[0].startswith("host: settings unavailable ("), lines[0])
                    self.assertIn("config.toml", lines[0])
                    folder = runs / run_id
                    if plain:
                        self.assertIn(f"  result: {folder}/result.md  record/logs: {folder}", lines)
                    else:
                        self.assertIn("! needs you", self.row(done.out, run_id))
                        self.assertIn(f"  result: {folder}/result.md", lines)
                        self.assertIn(f"  record: {folder}/run.json", lines)
                    marked = json.loads((folder / "run.json").read_text())[LOOKED]
                    self.assertIsInstance(marked, (int, float))
                    advice = f"  continue: ak run resume {run_id} --rounds 3"
                    if has_saved:
                        self.assertIn(advice, lines)
                    else:
                        self.assertFalse(any(line.startswith("  continue:") for line in lines), done.out)
                    again = home.ak("run", "status", run_id, *(["--plain"] if plain else []))
                    self.assertEqual(again.code, 0, again.err)
                    self.assertEqual(json.loads((folder / "run.json").read_text())[LOOKED], marked)
                    if not plain:
                        self.assertIn("✓ done", self.row(again.out, run_id))

            as_json = home.ak("run", "status", cases[0][0], "--json")
            self.assertEqual(as_json.code, 0, as_json.err)
            rows = json.loads(as_json.out)
            self.assertEqual([entry["run_id"] for entry in rows], [cases[0][0]])
            self.assertEqual(rows[0]["paths"]["result"], str(runs / cases[0][0] / "result.md"))
            self.assertEqual(rows[0]["paths"]["record"], str(runs / cases[0][0] / "run.json"))

            missing = home.ak("run", "status", "20261020-0900-nosuch")
            self.assertEqual((missing.code, missing.out), (2, ""))
            self.assertEqual(missing.err, f"ak run: no such run: 20261020-0900-nosuch "
                                          f"(looked in {runs})\n")

            ordinary = home.ak("run", "status")
            self.assertEqual((ordinary.code, ordinary.out), (2, ""))
            self.assertIn("config.toml", ordinary.err)

            skipped = home.ak("run", "status", no_review)
            self.assertEqual((skipped.code, skipped.out), (2, ""))
            self.assertIn("config.toml", skipped.err)
            self.assertNotIn("tree_stopped", json.loads(no_review_file.read_text()))

            home.write(".agentkit/config.toml", valid_config)
            listed = home.ak("run", "status")
            self.assertEqual(listed.code, 0, listed.err)
            self.assertIn("cpus", listed.out.splitlines()[0])
            self.assertNotIn("unavailable", listed.out.splitlines()[0])
            self.assertIn("✓ done", self.row(listed.out, cases[0][0]))
            for run_id, plain, _ in cases:
                with self.subTest(config="valid", run_id=run_id, plain=plain):
                    done = home.ak("run", "status", run_id, *(["--plain"] if plain else []))
                    self.assertEqual(done.code, 0, done.err)
                    lines = done.out.splitlines()
                    self.assertTrue(lines[0].startswith("host: "), lines[0])
                    self.assertIn("cpus", lines[0])
                    self.assertNotIn("unavailable", lines[0])
                    folder = runs / run_id
                    if plain:
                        self.assertIn(f"  result: {folder}/result.md  record/logs: {folder}", lines)
                    else:
                        self.assertIn(f"  result: {folder}/result.md", lines)
                        self.assertIn(f"  record: {folder}/run.json", lines)
                    self.assertIn(f"  continue: ak run resume {run_id} --rounds 3", lines)


if __name__ == "__main__":
    unittest.main()
