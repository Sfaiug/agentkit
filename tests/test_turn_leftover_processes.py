"""Every harness's turn stops and logs its detached commands without another call."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, run, turns, worker


# Popen can return before the kernel shows the child's own environment and command line in
# /proc; the line it prints comes from the program itself, so by then both are its own.
SLEEPER = [sys.executable, "-c", "import time; print(flush=True); time.sleep(300)"]
ADAPTER = f"#!{sys.executable}\nSLEEPER = {SLEEPER!r}\n" + r'''import json, os, subprocess, sys
from pathlib import Path
if sys.argv[1] == "auth":
    print("fixture token")
    sys.exit(0)
out = Path(sys.argv[6])
root = Path(os.environ["TURN_FIXTURE"])
calls = root / "calls.jsonl"
n = len(calls.read_text().splitlines()) if calls.exists() else 0
with calls.open("a") as fh:
    fh.write(json.dumps({"marker": os.environ["AGENTKIT_RUN"],
                         "prompt": Path(sys.argv[5]).read_text(),
                         "session": sys.argv[7:]}) + "\n")
if n == 0 or os.environ.get("TURN_LEAK_EVERY") == "1":
    subprocess.Popen(SLEEPER, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, start_new_session=True).stdout.readline()
(out / "final.md").write_text("## Summary\nFinished." if n else "## Summary\nStarted.")
(out / "session_id").write_text("fixture-session")
(out / "stderr.log").write_text("")
(out / "events.jsonl").write_text("")
'''


class TurnLeftoverProcesses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-turn-processes-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "TURN_FIXTURE": str(self.root), "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", config.SESSION_ENV: "", config.RUN_DIR_ENV: ""}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(config, "RUNS", self.root / "runs"))
        run_id = f"acme-turn-{self.root.name}"
        self.marker = worker.run_marker(run_id)
        self.stack.enter_context(patch.object(run._RUN_CONTEXT, "state",
                                              {"run_id": run_id, "run_depth": 0},
                                              create=True))
        self.stack.enter_context(patch.object(turns, "memory_cap_note"))
        self.stack.enter_context(patch.object(turns, "note_turn_meters"))
        self.stack.enter_context(patch.object(run.usage, "account", return_value=(None, True)))
        adapter = self.root / "adapter.sh"
        adapter.write_text(ADAPTER)
        adapter.chmod(0o755)
        self.stack.enter_context(patch.object(config, "adapter", return_value=adapter))
        self.cfg = {"models": {"w": {"harness": "codex", "model": "fixture", "effort": "low",
                                    "provider": "fixture"}}, "providers": {"fixture": {}}}
        self.logs = []
        self.children = []
        # Box PIDs are local to its namespace. Host scans and signals see only
        # the fixture's unboxed helpers, never a same-numbered host process.
        listdir = os.listdir

        def fixture_entries(path):
            if str(path) == "/proc":
                return [str(pid) for pid in self.pids()]
            return listdir(path)

        self.stack.enter_context(patch.object(worker.os, "listdir", side_effect=fixture_entries))
        self.stack.enter_context(patch.object(worker, "_lineage", return_value={os.getpid()}))
        kill = os.kill

        def fixture_kill(pid, sig):
            if sig:
                self.assertIn(pid, self.pids(), "signal outside fixture")
            return kill(pid, sig)

        self.stack.enter_context(patch.object(worker.os, "kill", side_effect=fixture_kill))
        self.addCleanup(self.reap)

    def pids(self):
        return [proc.pid for proc in self.children]

    def reap(self):
        for pid in self.pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for proc in self.children:
            proc.wait()

    def launch(self, role="executor"):
        out = self.root / "run" / "round-1" / role
        # Default silence limit: a 30s wall-clock cap trips under heavy landing load,
        # triggering box teardown (`proc.kill` -> `fixture_kill`) and a retry.
        return turns.call_retrying(self.cfg, "w", "task body", self.root, out,
                                 role, None, self.logs.append)

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def spawn(self, marker):
        proc = subprocess.Popen(SLEEPER, env={**os.environ, worker.RUN_MARKER: marker},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        self.children.append(proc)
        with proc.stdout as started:
            started.readline()
        self.assertIn(f"{worker.RUN_MARKER}={marker}".encode(),
                      Path(f"/proc/{proc.pid}/environ").read_bytes().split(b"\0"))
        return proc

    def test_non_claude_nohup_is_stopped_without_another_call(self):
        code, text, session, dead = self.launch()
        self.assertEqual(worker.marked_pids(self.marker), [], "turn left its nohup child running")
        self.assertTrue(any(" ".join(SLEEPER) in line for line in self.logs), self.logs)
        calls = self.calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual((code, text, session, dead),
                         (0, "## Summary\nStarted.", "fixture-session", False))
        self.assertTrue(all(call["marker"].startswith(f"{self.marker}/turn-") for call in calls))

    def test_turn_cleanup_spares_suite_helpers_and_other_turns(self):
        markers = (self.marker, f"{self.marker}/suite", f"{self.marker}/turn-other")
        neighbours = [self.spawn(marker) for marker in markers]
        self.launch()
        for proc in neighbours:
            self.assertIsNone(proc.poll(), "turn cleanup killed a neighbour")
        self.assertEqual(set(worker.marked_pids(self.marker)), {proc.pid for proc in neighbours})

    def test_cleanup_works_on_every_other_harness(self):
        for harness in ("claude", "muse", "opencode", "grokbuild", "antigravity"):
            with self.subTest(harness=harness):
                self.cfg["models"]["w"]["harness"] = harness
                (self.root / "calls.jsonl").write_text("")
                self.launch()
                self.assertEqual(worker.marked_pids(self.marker), [])
                self.assertEqual(len(self.calls()), 1)

    def test_reviewer_leftovers_are_stopped_without_another_call(self):
        self.launch("reviewer")
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(worker.marked_pids(self.marker), [])

    def test_a_harness_that_always_leaks_still_gets_one_call(self):
        with patch.dict(os.environ, {"TURN_LEAK_EVERY": "1"}):
            self.launch()
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(worker.marked_pids(self.marker), [])
        self.assertEqual(sum(" ".join(SLEEPER) in line for line in self.logs), 1)

    def test_failed_auth_turn_still_ends_its_processes(self):
        helper = self.spawn(self.marker)

        def expired(*_args, env=None, **_kw):
            self.spawn(env[worker.RUN_MARKER])
            raise worker.LoginExpired("codex", "fixture token expired")

        with patch.object(worker, "call", side_effect=expired), \
                self.assertRaises(worker.LoginExpired):
            self.launch()
        self.assertEqual(worker.marked_pids(self.marker), [helper.pid])
        self.assertTrue(any(" ".join(SLEEPER) in line for line in self.logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
