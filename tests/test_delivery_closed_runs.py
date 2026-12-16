"""A diagnostic's read of the runs leaves out only old runs whose ending is settled, and once it
remembers them parses none of those again while their bytes stay the same.

Offline: a temporary HOME, receipts written as runs write them, and the JSON parser's calls counted
rather than time.  The reader keeps nothing between reads in its process, so every read is cold.
"""

from pathlib import Path
import json
import os
import shutil
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig  # noqa: E402
from fixtures.akbin import Home, REPO, owner  # noqa: E402
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import closed_runs, config, handback, orch, record  # noqa: E402

SINCE, OLD, PAST = 5000, 1000, 200
SETTLED = [{"handed_back": 9995}, {"reported": True}, {"state": "stopped"}, {"handed_back": True}]
KEPT = {    # each started long ago unless it says otherwise, and none settled before SINCE
    "owed": {"state": "fail"},
    "missed": {"handed_back": 9980},             # an earlier attempt's: this one ended at 9990
    "retried": {"state": "error", "error_retry_at": 9999, "owner": "acme-api"},   # its seat's
    "gated": {"handed_back": 9995, "gate_turn": {"pid": 1}},
    "running": {"state": "running"}, "queued": {"state": "queued"},
    "waiting": {"state": "waiting"}, "unknown": {"state": "parked", "handed_back": 9995},
    "undated": {"started_at": None, "handed_back": 9995},
    "worded": {"started_at": "1000", "handed_back": 9995},
    "yes": {"started_at": True, "handed_back": 9995},
    "endless": {"started_at": float("-inf"), "handed_back": 9995},
    "cutoff": {"started_at": SINCE, "handed_back": 9995},
    "recent": {"started_at": SINCE + 1, "handed_back": 9995},
}


class ClosedRuns(Sandbox):
    def setUp(self):
        super().setUp()
        for n in range(PAST):
            self.ended(f"past-{n:03}", started_at=OLD + n, **SETTLED[n % len(SETTLED)])
        for name, extra in KEPT.items():
            self.ended(name, **{"started_at": OLD, **extra})
        config.session_path("acme-api").write_text("{}")
        for name in ("torn", "piped", "empty", "listed", "numbered", "named"):   # read past
            (config.RUNS / name).mkdir()
        (config.RUNS / "torn/run.json").write_text('{"state": "pa')
        os.mkfifo(config.RUNS / "piped/run.json")
        (config.RUNS / "listed/run.json").write_text("[]")
        (config.RUNS / "numbered/run.json").write_text('{"state": "queued", "policy": 7}')
        (config.RUNS / "named/run.json").write_text('{"state": "queued", "policy": "rounds"}')
        self.hint = config.STATE / closed_runs.HINT
        self.cold, self.parses = self.read()

    def read(self, **kw):
        """`pending(SINCE)`, and how many times JSON was parsed for it."""
        with patch.object(json, "loads", wraps=json.loads) as loads:
            return closed_runs.pending(SINCE, **kw), loads.call_count

    def fresh(self, *names):
        return [(config.RUNS / name, record.read_state(config.RUNS / name))
                for name in sorted({*KEPT, *names})]

    def rewrite(self, name, **change):
        """The run's receipt changed at its size and its modification time, as a coarse stamp or
        a clock stepped back leaves two writes."""
        path = config.RUNS / name / "run.json"
        before, info = path.read_text(), path.stat()
        state = {key: value for key, value in {**json.loads(before), **change}.items()
                 if value is not None}
        after = json.dumps(state, indent=2)
        path.write_text(after[:-1] + " " * (len(before) - len(after)) + "}")
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(path.stat().st_size, info.st_size)

    def test_a_remembered_past_is_read_without_parsing_it(self):
        self.assertEqual(self.cold, self.fresh())
        self.assertEqual(self.parses, PAST + len(KEPT) + 4)       # and those four read past
        self.assertEqual(closed_runs.pending(float("nan")),       # nothing is before it
                         self.fresh(*(f"past-{n:03}" for n in range(PAST))))
        self.assertFalse(self.hint.exists())                      # a default read writes nothing
        with patch.object(orch, "replace_file", wraps=orch.replace_file) as replaced:
            self.assertEqual(self.read(remember=True)[0], self.cold)
            hint = json.loads(self.hint.read_text())
            self.hint.write_text(json.dumps(hint, indent=2))        # its entries as they were
            warm, parses = self.read(remember=True)
        self.assertEqual(warm, self.cold)
        self.assertEqual(parses, 1 + self.parses - PAST)          # the hint, and no past run
        self.assertEqual(replaced.call_count, 1)                  # unchanged, it is not written
        self.assertEqual(set(hint), {f"past-{n:03}" for n in range(PAST)} | {"cutoff", "recent"})
        self.assertEqual({len(entry[1]) for entry in hint.values()}, {64})
        # The retried error owes nothing while its seat may retry it, and its ending again once
        # the wall clock steps back before it ended, its bytes and coarse stamp as they were.
        retried, owed = record.read_state(config.RUNS / "retried"), []
        for now in (10000, OLD, 10000):
            with patch.object(time, "time", return_value=now):
                owed.append(handback.owes_ending(retried))
                self.assertEqual(self.read(), (warm, parses))
        self.assertEqual(owed, [False, True, False])

    def test_changed_bytes_are_parsed_again_whatever_their_size_and_time(self):
        self.read(remember=True)
        self.rewrite("past-000", state="running", handed_back=None)            # resumed
        self.rewrite("past-001", state="queued", reported=None, started_at=SINCE + 1)   # new
        self.rewrite("past-002", started_at=SINCE + 2)          # settled, yet not before SINCE
        shutil.rmtree(config.RUNS / "past-003")
        warm, parses = self.read(remember=True)
        self.assertEqual(warm, self.fresh("past-000", "past-001", "past-002"))
        self.assertEqual(parses, 1 + self.parses - PAST + 3)
        hint = json.loads(self.hint.read_text())
        self.assertNotIn("past-000", hint)
        self.assertNotIn("past-001", hint)
        self.assertNotIn("past-003", hint)
        self.assertEqual(hint["past-002"][0], SINCE + 2)

    def test_a_hint_wrong_in_any_way_costs_parses_only(self):
        self.read(remember=True)
        hint = json.loads(self.hint.read_text())
        data = {name: (config.RUNS / name / "run.json").read_bytes() for name in ("yes", "endless")}
        hint["recent"][0] = OLD + 1                         # a digit changed: 5001 read as 1001
        hint["past-004"][1] = hint["past-004"][1].translate(str.maketrans("0123456789",
                                                                          "1234567890"))
        hint["past-005"] = hint["past-005"][:1]
        hint["past-006"] = {"start": OLD + 6}
        hint["yes"] = [True, closed_runs._digest(True, data["yes"])]
        hint["endless"] = [float("-inf"), closed_runs._digest(float("-inf"), data["endless"])]
        self.hint.write_text(json.dumps(hint))
        warm, parses = self.read()
        self.assertEqual(warm, self.cold)
        self.assertEqual(parses, 1 + self.parses - PAST + 3)      # past-004, -005 and -006
        self.read(remember=True)
        self.assertEqual(self.read(), (warm, 1 + self.parses - PAST))     # each entry repaired
        hint = json.loads(self.hint.read_text())
        hint["past-007"][0] = float(hint["past-007"][0])  # equal to its start, yet another digest
        self.hint.write_text(json.dumps(hint))
        self.assertEqual(self.read(remember=True), (warm, 2 + self.parses - PAST))   # parsed
        self.assertEqual(self.read(), (warm, 1 + self.parses - PAST))     # then repaired
        for broken in ("{", "[]", '{"past-000": null}', "\0"):
            self.hint.write_text(broken)
            self.assertEqual(self.read()[0], self.cold, broken)
        with self.hint.open("wb") as file:
            file.write(b"torn")
            file.truncate(1024 ** 3)
        self.assertEqual(self.read(), (self.cold, self.parses))     # hint skipped, not parsed
        self.hint.unlink()
        self.hint.mkdir()                                           # unreadable and unwritable
        self.assertEqual(self.read(remember=True)[0], self.cold)


class DoctorClosedRuns(unittest.TestCase):
    def test_doctor_skips_remembered_past_in_cold_process_and_finds_reopened_run(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            home.ticked()
            old, pid = (now := time.time()) - 2 * 86400, os.getpid()
            hint = home.path / ".agentkit/state" / closed_runs.HINT
            probe = ("import io, json, resource, sys; from contextlib import redirect_stdout; "
                     "from unittest.mock import patch; from agentkit import record, watch\n"
                     "resource.setrlimit(resource.RLIMIT_AS, (256 << 20,) * 2)\n"
                     "with patch.object(record, '_parsed', wraps=record._parsed) as p, "
                     "redirect_stdout(io.StringIO()) as o: print(json.dumps([watch.doctor([]), p.call_count, o.getvalue()]), file=sys.__stdout__)")
            def doctor():
                done = home.run(sys.executable, "-c", probe, env={"PYTHONPATH": str(REPO)})
                self.assertEqual(done.code, 0, done.out + done.err)
                return json.loads(done.out)
            self.assertTrue(doctor()[:2] == [0, 0] and not hint.exists())
            settled = ({"handed_back": now - 86400}, {"reported": True}, {"state": "stopped"}, {"handed_back": True})
            for n in range(PAST):
                home.write(f".agentkit/runs/past-{n:03}/run.json", {"run_id": f"past-{n:03}",
                    "state": "pass", "started_at": old - n, "finished_at": old, **settled[n % 4]}, ago=600)
            self.assertEqual(doctor()[:2], [0, PAST])
            self.assertEqual((warm := doctor())[:2], [0, 0])
            self.assertIn("runs  0 started in the last day · 0 ended · 0 going · 0 endings owed",
                          warm[2].splitlines())
            self.assertIn("gates  admission never held · suite turns never held · memory never held",
                          warm[2].splitlines())
            for name, state in (
                ("past-000", {"run_id": "past-000", "state": "running", "started_at": old,
                              **owner(pid), "gate_turn": {"pid": pid, "since": now - 20, "of": "acme"}}),
                ("past-001", {"run_id": "past-001", "state": "fail", "started_at": old, "finished_at": now - 600})):
                path = home.path / ".agentkit/runs" / name / "run.json"
                info = path.stat()
                path.write_text(json.dumps(state))
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            (home.path / ".agentkit/runs/restored").symlink_to("restored")
            code, parses, out = doctor()
            self.assertTrue((code, parses) == (0, 2) and "1 ending owed" in out
                            and "suite turns holding now" in out, (code, parses, out))
            with hint.open("wb") as file:
                file.write(b"torn")
                file.truncate(1024 ** 3)
            code, parses, out = doctor()
            self.assertTrue((code, parses) == (0, PAST) and "1 ending owed" in out, (code, parses, out))
            self.assertEqual(doctor()[1], 2)                        # oversized hint replaced


if __name__ == "__main__":
    unittest.main()
