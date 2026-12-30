"""A diagnostic's read of the runs leaves out only old runs whose ending is settled, and once it
remembers them parses none of those again while their bytes stay the same.

Offline: a temporary HOME, receipts written as runs write them, and the JSON parser's calls counted
rather than time.  The reader keeps nothing between reads in its process, so every read is cold.
"""

from contextlib import redirect_stdout
from pathlib import Path
import hashlib
import io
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
from fixtures.sandbox import Sandbox, parses  # noqa: E402
from agentkit import closed_runs, config, handback, history, look, night_review  # noqa: E402
from agentkit import orch, record, watch  # noqa: E402

SINCE, OLD, PAST = 5000, 1000, 200
SETTLED = [{"handed_back": 9995}, {"reported": True}, {"state": "stopped"}, {"handed_back": True}]
KEPT = {    # each started long ago unless it says otherwise, and none settled before SINCE
    "owed": {"state": "fail"},
    "missed": {"handed_back": 9980},             # an earlier attempt's: this one ended at 9990
    "retried": {"state": "error", "error_retry_at": 9999, "owner": "acme-api"},   # its seat's
    "gated": {"handed_back": 9995, "gate_turn": {"pid": 1}},
    "running": {"state": "running"}, "queued": {"state": "queued"},
    "numbered": {"state": "queued", "policy": 7},
    "named": {"state": "queued", "policy": "rounds"},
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
        for name in ("torn", "piped", "empty", "listed"):   # read past
            (config.RUNS / name).mkdir()
        (config.RUNS / "torn/run.json").write_text('{"state": "pa')
        os.mkfifo(config.RUNS / "piped/run.json")
        (config.RUNS / "listed/run.json").write_text("[]")
        self.hint = config.STATE / closed_runs.HINT
        self.cold, self.parses = self.read()

    def read(self, *, remember=False):
        """The pending runs and how many times JSON was parsed for them."""
        with patch.object(json, "loads", wraps=json.loads) as loads:
            runs, save = closed_runs.pending(SINCE)
            if remember:
                save()
            return runs, loads.call_count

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
        self.assertEqual(self.parses, PAST + len(KEPT) + 2)       # torn and listed
        self.assertEqual(closed_runs.pending(float("nan"))[0],    # nothing is before it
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
        for name, start in (("yes", True), ("endless", float("-inf"))):
            hint[name] = [start, closed_runs._digest(start, data[name], False, False), False, False]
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

    def test_pre_upgrade_hint_is_rechecked_under_current_settlement_rules(self):
        directory = self.ended("interrupted-owed", state="error", started_at=100,
                               finished_at=float("-inf"), interrupted_at=99500, handed_back=93000)
        data = (directory / "run.json").read_bytes()
        old_digest = hashlib.sha256(b"%r\n%d%d\n" % (100, False, False) + data).hexdigest()
        self.hint.write_text(json.dumps({"interrupted-owed": [100, old_digest, False, False]}))
        cached, save = closed_runs.pending(13600)
        self.assertIn("interrupted-owed", [run.name for run, _ in cached])
        cached_health = watch.runs_health(cached, 100000)
        save()
        self.assertNotIn("interrupted-owed", json.loads(self.hint.read_text()))
        self.hint.unlink()
        fresh_health = watch.runs_health(closed_runs.pending(13600)[0], 100000)
        self.assertEqual(cached_health, fresh_health)
        self.assertIn("1 ending owed",
                      watch.runs_health([(d, s) for d, s in cached if d == directory], 100000)[0])


class NightTotals(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(time, "time", return_value=20 * night_review.DAY))
        self.stack.enter_context(patch.object(orch, "slice_line", return_value="slice test"))
        self.stack.enter_context(patch.object(watch, "tick_health", return_value=("ok", False)))
        self.hint = config.STATE / closed_runs.HINT

    def row(self, name, merged=None, *, checkout="/work/acme", week=0, broken="", reported=True,
            **fields):
        at = time.time() - 2 * night_review.DAY - week * night_review.WEEK
        history.start_run(name, repo="acme", started_at=at - 1)
        history.update_run(name, finished_at=at, final_state="pass", broke_after_merge=broken,
                           **fields)
        if merged is not None:
            path = config.RUNS / name / "run.json"
            path.parent.mkdir()
            path.write_text(json.dumps(dict(run_id=name, repo=checkout, merged=merged,
                                            state="pass", reported=reported, started_at=at - 1,
                                            finished_at=at)))
            return path

    def doctor(self, decodes, fallback=()):
        with patch.object(record, "_parsed", wraps=record._parsed) as read, parses() as reopened, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(watch.doctor([]), 0)
        self.assertEqual(read.call_count, decodes)
        self.assertEqual(set(reopened), set(fallback))
        line, = [line for line in out.getvalue().splitlines() if line.startswith("night review  ")]
        return line

    def test_cold_and_warm_doctor_match_ordinary_night_totals_without_reopening_receipts(self):
        path = self.row("live", "yes", broken="health")
        self.row("unmerged", False, landing_breaks=1, landing_flakes=None)
        self.row("temporary", True, checkout="/home/me/.agentkit/tmp/acme", changed_lines=1)
        suite = self.row("suite", True, repo=history.SANDBOX_REPO)
        self.row("sized", False, changed_lines=0)
        self.row("break", False, landing_breaks=1, week=1, broken="health")
        self.row("flake", False, landing_flakes=1, week=1)
        self.row("gone", week=1, changed_lines=1)
        self.row("missing")
        expected = night_review.doctor_line()
        self.assertIn("1/2 (50.0%) · 1/3 (33.3%)", expected)
        for count in (7, 0):
            self.assertEqual(self.doctor(count, ("gone", "missing")), expected)

        hint = json.loads(self.hint.read_text())
        hint["live"][2] = True
        hint["unmerged"][3] = True
        hint["sized"][2] = 0
        hint["temporary"][3] = 1
        start = hint["suite"][0]
        hint["suite"] = [start, hashlib.sha256(b"%r\n%s" % (start, suite.read_bytes())).hexdigest()]
        self.hint.write_text(json.dumps(hint))
        for count in (5, 0):
            self.assertEqual(self.doctor(count, ("gone", "missing")), expected)
        path.unlink()
        self.assertEqual(self.doctor(0, ("gone", "missing", "live")), night_review.doctor_line())
        self.assertNotIn("live", json.loads(self.hint.read_text()))

    def test_pending_runs_share_the_read_even_when_the_hint_cannot_be_written(self):
        self.row("owed", True, reported=False)
        self.row("closed", True)
        self.row("./closed/", broken="health")   # older spelling outside the snapshot
        expected = night_review.doctor_line()
        self.assertIn("1/3", expected)
        with patch.object(orch, "replace_file", side_effect=OSError):
            self.assertEqual(self.doctor(4, ("closed",)), expected)
        self.assertFalse(self.hint.exists())
        for count in (4, 3):    # the older spelling still reads its repo and merge
            self.assertEqual(self.doctor(count, ("closed",)), expected)

    def test_a_replacement_after_the_scan_reaches_other_readers_and_the_next_doctor(self):
        path = self.row("fix", 1, broken="health")
        state = json.loads(path.read_text())
        state["run_id"] = "elsewhere"
        path.write_text(json.dumps(state))
        expected = night_review.doctor_line()
        self.assertIn("1/1", expected)
        self.assertEqual(self.doctor(1), expected)

        def replace(runs):
            info = path.stat()
            state["merged"] = 0
            path.write_text(json.dumps(state))
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            self.assertEqual(path.stat().st_size, info.st_size)
            return "idle"

        with look.one_look(), patch.object(watch, "gates_health", side_effect=replace):
            self.assertEqual(self.doctor(0), expected)
            self.assertEqual(record.saved(path.parent), state)
            self.assertEqual(night_review.reading()[1], [(0, 0), (0, 0)])
        self.assertEqual(self.doctor(1), night_review.doctor_line())
        self.assertEqual(self.doctor(0), night_review.doctor_line())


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
