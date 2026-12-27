"""A delivery asks who is still going without opening or keeping archived histories."""

import json
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, handback, look, parsed, record, watch


def put(name, state, seat="acme", **fields):
    directory = config.RUNS / name
    directory.mkdir(exist_ok=True)
    body = {"run_id": name, "state": state, "launched_session": seat, **fields}
    fresh = directory / "next.json"
    fresh.write_text(json.dumps(body))
    fresh.replace(directory / "run.json")


def wakes(seat, records=None):
    return handback.ends_wait({"run_id": f"merge-{seat}", "launched_session": seat}, records)


class LiveNotice(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        config.session_path("acme").write_text("{}")
        config.session_path("old").write_text('{"renamed": "acme"}')
        for n in range(120):
            put(f"archive-{n}", record.ENDED[n % len(record.ENDED)],
                round_summaries=[{"summary": "x" * 4096}])
        put("finished", "pass", finished_at=9999)
        put("previous", "running", run_id="merge-acme")
        put("retry", "error", None, session="old", finished_at=9990, error_retry_at=10020)
        put("line", "waiting", "web", waiting_on={"line": "widget"}, handed_back=True)
        put("other", "running", "api")
        put("dry", "exhausted", "dial", quota_dry=True)
        put("spent", "exhausted", "idle")
        record.branches("widget")    # warm just the compact fields

    def check_reads(self, opened, *, cold=False):
        expected = ["dry", "line", "other", "previous", "retry", "spent"]
        whole = sorted(p.parent.name for p in config.RUNS.glob("*/run.json")
                       if parsed.kept(p, record._state))
        self.assertEqual(whole, expected)
        self.assertCountEqual(opened, [d.name for d in record.run_dirs()] if cold else expected)

    def test_cold_archive_opens_once_and_stays_compact(self):
        for records in (None, watch.Census()):
            parsed._KEPT.clear()
            with parses() as opened:
                self.assertFalse(wakes("acme", records))
                with patch.object(time, "time", return_value=time.time() + watch.LIVE_INTERVAL):
                    self.assertFalse(wakes("web", records))
            self.check_reads(opened, cold=True)

    def test_retired_errors_stay_compact(self):
        config.session_path("tools").write_text("{}")
        large = "x" * 4096
        for n, at in enumerate((None, True, False, "10020", large, [large], {"at": large})):
            put(f"retired-{n}", "error", "tools", finished_at=9990, error_retry_at=at)
        record.branches("widget")
        census = watch.Census()
        with parses() as opened:
            self.assertTrue(wakes("tools", census))
        self.check_reads(opened)
        for path in config.RUNS.glob("retired-*/run.json"):
            self.assertNotIn(large, json.dumps(parsed.kept(path, record._named)[1]))

        put("retired-0", "error", "tools", finished_at=9990, error_retry_at=0.0)
        with patch.object(time, "time", return_value=time.time() + watch.LIVE_INTERVAL), \
                parses() as opened:
            self.assertFalse(wakes("tools", census))
            config.session_path("tools").unlink()
            self.assertTrue(wakes("tools", census))
        self.assertEqual(opened, ["retired-0"])

    def test_a_full_census_skips_renames_of_finished_work_and_follows_an_active_retry(self):
        put("old-result", "pass", "retired")
        records = record.runs_now()
        with patch.object(config, "resolve_session", wraps=config.resolve_session) as resolve:
            self.assertFalse(wakes("acme", records))
            self.assertNotIn("retired", [c.args[0] for c in resolve.call_args_list])
        config.session_path("old").write_text('{"renamed": "api"}')
        self.assertTrue(wakes("acme", records))

    def test_direct_asks_reuse_wholes_and_recheck_retry_admission(self):
        with parses() as opened:
            self.assertFalse(wakes("acme"))
            self.assertFalse(wakes("web"))
            self.assertFalse(wakes("dial"))
            self.assertTrue(wakes("idle"))
            for records in (None, watch.Census()):
                config.session_path("acme").unlink()
                with patch.object(time, "time", return_value=9990 + 86400 - 1):
                    self.assertTrue(wakes("acme", records))
                    config.session_path("acme").write_text("{}")
                    self.assertFalse(wakes("acme", records))
                with patch.object(time, "time", return_value=9990 + 86400):
                    self.assertTrue(wakes("acme", records))
        self.check_reads(opened)

    def test_requeued_error_still_counts_when_its_old_retry_window_expires(self):
        census = watch.Census()
        expires = 9990 + 86400
        with patch.object(time, "time", return_value=expires - 1):
            self.assertFalse(wakes("acme", census))
        put("retry", "queued")
        with patch.object(time, "time", return_value=expires), parses() as opened:
            self.assertFalse(wakes("acme", census))
            self.assertEqual(opened, ["retry"])

    def test_six_asks_share_one_census_and_see_an_ending_before_refresh(self):
        census = watch.Census()
        seats = ("acme", "web", "api", "dial", "idle", "acme")
        expected = [False, False, False, False, True, False]
        ready = threading.Barrier(len(seats))

        def ask(seat):
            ready.wait(timeout=10)
            return wakes(seat, census)

        with patch.object(record, "run_paths", wraps=record.run_paths) as scans, parses() as opened, \
                ThreadPoolExecutor(len(seats)) as pool:
            self.assertEqual(list(pool.map(ask, seats)), expected)
            self.assertEqual(scans.call_count, 1)
            self.check_reads(opened)
            opened.clear()
            put("retry", "pass")
            put("other", "pass", "api")
            put("new", "queued")
            self.assertTrue(wakes("acme", census))
            for name in ("other", "retry"):
                path = config.RUNS / name / "run.json"
                self.assertIsNone(parsed.kept(path, record._state))
                self.assertEqual(parsed.kept(path, record._named)[1]["state"], "pass")
            self.assertTrue(wakes("api", census))
            self.assertEqual((scans.call_count, opened), (1, ["other", "retry"]))
            with patch.object(time, "time", return_value=time.time() + watch.LIVE_INTERVAL):
                self.assertEqual(list(pool.map(ask, seats)), [False, False, True, False, True, False])
            self.assertEqual((scans.call_count, opened), (2, ["other", "retry", "new"]))
            for name in ("other", "retry"):
                self.assertIsNone(parsed.kept(config.RUNS / name / "run.json", record._state))

    def test_supplied_records_and_the_pass_snapshot_win_over_disk(self):
        with parses() as opened:
            self.assertTrue(wakes("acme", []))
            self.assertFalse(wakes("idle", [(None, {"run_id": "peer", "session": "idle",
                                                    "state": "running"})]))
        self.assertEqual(opened, [])
        with look.one_look(), patch.object(record, "run_paths", wraps=record.run_paths) as scans:
            record.runs()
            put("retry", "pass")
            put("finished", "running")
            put("new", "running")
            self.assertFalse(wakes("acme"))
            census = watch.Census()
            self.assertTrue(wakes("acme", census))
            self.assertEqual(scans.call_count, 1)
            with patch.object(time, "time", return_value=time.time() + watch.LIVE_INTERVAL):
                self.assertFalse(wakes("acme", census))
            self.assertEqual(scans.call_count, 2)


if __name__ == "__main__":
    unittest.main()
