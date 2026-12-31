"""Every change lands through the whole suite.

Whatever files it names, a change lands only through one whole suite, its merge ending with
`Suite-Passed-Tree: <tree>`: on a target declaring `health:` and `deployed:`, its suite timed on
record, a reviewed change of prose alone or of an image alone whose review ran its chosen tests
green, and such a run resumed from a verdict of looks alone (`land`, `looks`) an older ak saved.

Black-box: `AK_BIN` on tests/fixtures/akline.py's project, fakeadapter.py's harnesses, fakegh.py,
host readings injected: busy as a run parks, so a 40-minute suite waits for company, else idle.
"""

import contextlib
import fcntl
import json
from pathlib import Path
import shlex
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akline import RUNNER, SUITE, Line
from fixtures.fakegh import GitHub
from fixtures.notes import Notes
from test_key_history_db import ORIGINAL

BUSY = {"cpus": 4, "load": 4, "free_mb": 16000}     # no processor idle
IDLE = {"cpus": 4, "load": 0, "free_mb": 16000}
RULES = f"---\ntests: {SUITE}\nhealth: true\ndeployed: true\n---\n# acme\n"
NAMED = RUNNER.replace('"t/$t"', '"t/${t#t/}"')     # a test as the record spells it runs too
# prose outside the project's `content:` only shrinks
PROSE, IMAGE = {"news.md": "Old news.\n"}, {"logo.png": "blink\n"}


class EveryChangeLandsThroughTheWholeSuite(unittest.TestCase):
    def line(self, test="t/ok.sh", **files):
        """A line holding `files`, `test` timed and, so a review chooses it, red on ak's record."""
        notes = Notes()
        self.addCleanup(notes.close)
        send = ("import socket, sys; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)"
                f".sendto(sys.stdin.buffer.read(), {notes.address!r})")
        suite = files.pop("suite.sh", NAMED).replace('>>"$log"; tests=$(cat',
                                                     f'| python3 -c {shlex.quote(send)}; tests=$(cat')
        line = Line({"AGENTS.md": RULES, "suite.sh": suite, "t/ok.sh": "true\n",
                     "news.md": "Old news.\nMore news.\n", **files})
        self.addCleanup(line.close)
        # A review's checkout goes away with its own Git storage.
        runs, chosen = line.runs, []

        def observed():
            chosen.extend(tuple(row.rstrip("\n").split(" ", 1)) for row in notes.since())
            return chosen + runs()

        line.runs = observed
        line.home.env.pop("AK_MAX_RUNS")         # its 0 lifts every host gate
        line.home.env.pop("AK_NOTIFY_SINK")      # under a sink ak keeps no history of a run
        line.home.env["AK_HOST_READINGS"] = json.dumps(IDLE)
        line.rig.git("config", "ak.repository", "0123456789ab")
        line.home.write(".agentkit/state/test-times-0123456789ab.json", {test: 1})
        GitHub(line.home).grant(line.rig.slug, "WRITE")
        akconfig.write(line.home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        with contextlib.closing(sqlite3.connect(line.home.path / ".agentkit/history.db")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS runs (%s)" % ", ".join(map(" ".join, ORIGINAL)))
            db.execute("CREATE TABLE IF NOT EXISTS test_reds (run_id TEXT, round INTEGER, "
                       "kind TEXT, tree TEXT, test TEXT, flaky INTEGER, at REAL)")
            db.execute("INSERT INTO runs (run_id, repo, final_state) VALUES ('fix-0', ?, 'pass')",
                       (line.rig.name,))
            db.execute("INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                       "VALUES ('fix-0', 'landing', 'tree', ?, 0, ?)", (test, time.time()))
        return line

    def start(self, line, files, *flags):
        """The run writing `files` once `ak run` with `flags` returns."""
        fakeadapter.install(line.home, claude={**fakeadapter.WORK, "write": files,
                                               "commit": "look"}, codex="pass")
        task = taskfile.write(line.home, line.rig.path, "Change the looks",
                              done_when=tuple(f"test -s {path}" for path in files))
        before = set(taskfile.runs(line.home))
        done = line.home.ak("run", *flags, str(task), timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        directory, = set(taskfile.runs(line.home)) - before
        return directory

    def until(self, run_dir, done):
        """The run's record once `done` holds of it."""
        deadline = time.monotonic() + 300
        while not done(state := json.loads((run_dir / "run.json").read_text())):
            self.assertLess(time.monotonic(), deadline, state)
            time.sleep(0.2)
        return state

    def landed(self, line, run_dir):
        self.until(run_dir, lambda state: state.get("merged"))
        self.assertIn(("alone", ""), line.runs())       # its review ran the test it chose
        self.assertEqual(line.whole(), 1, line.runs())
        tree = line.rig.origin("rev-parse", "main^{tree}")
        message = line.rig.origin("log", "-1", "--format=%B", "main").rstrip()
        self.assertTrue(message.endswith(f"\n\nSuite-Passed-Tree: {tree}"), message)

    def test_prose_or_an_image_whose_chosen_tests_passed_lands_through_the_whole_suite(self):
        for files in (PROSE, IMAGE):
            with self.subTest(files=files):
                line = self.line()
                self.landed(line, self.start(line, files))

    def test_a_saved_verdict_of_looks_alone_lands_through_the_whole_suite_once_resumed(self):
        line = self.line()
        line.measured(40 * 60)
        line.home.env["AK_HOST_READINGS"] = json.dumps(BUSY)
        run_dir = self.start(line, PROSE, "--bg")
        turn = run_dir.parent / self.until(run_dir, lambda state: "line" in state.get(
            "waiting_on", {}) and not state.get("pid"))["waiting_on"]["line"]
        line.home.env["AK_HOST_READINGS"] = json.dumps(IDLE)
        with turn.with_suffix(".lander.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)    # no pass wakes or checks it till it rejoins
            state = self.until(run_dir, bool)   # as its line's last pass left it
            state["waiting_on"].update(land=state["review"]["tree_sha"], looks=True, after={})
            (run_dir / "run.json").write_text(json.dumps(state))
            line.home.spawn("run", "resume", run_dir.name)
            self.until(run_dir, lambda state: "land" not in (state.get("waiting_on") or {}))
        done = line.home.ak("run", "--lander", turn.name, timeout=600)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.landed(line, run_dir)

if __name__ == "__main__":
    unittest.main()
