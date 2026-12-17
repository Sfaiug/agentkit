"""`watch.resume_exhausted` and `watch.resume_errored` reuse unchanged parsed receipts across
passes while still seeing every replacement, fresh arrival, removal and lock-time change.

Offline: a real temporary runs directory, genuine worktrees and tasks, mocked `run.spawn_bg`,
`parsed.time.time_ns` as the freshness clock seam, and counted opens/parses rather than wall time.
"""

import copy
import json
import os
from pathlib import Path
import shutil
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses  # noqa: E402
from agentkit import config, orch, parsed, record, run, watch  # noqa: E402

OLD, WEEK = 40, 604800


def meter(name, used, resets_at):
    return {"name": name, "used": used, "resets_at": resets_at, "window_secs": WEEK, "pace": None}


class DeliveryRecoveryReads(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(parsed._KEPT, clear=True))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.now, self.repo = 10000, str(config.CODE / "acme")
        config.save_session(self.cfg, "seat", "fable", ["opus", "astra", "spark"])
        self.cfg["defaults"]["workers"] = [n for n in config.offered(self.cfg) if n != "fable"]
        for n in range(OLD):
            self.ended(f"past-{n:03}", owner="seat", repo=self.repo,
                       started_at=self.now - 7200 - n, finished_at=self.now - 3600 - n)
        self.past = {f"past-{n:03}" for n in range(OLD)}
        latest = max((config.RUNS / name / "run.json").stat().st_ctime_ns for name in self.past)
        self.clock_ns = [latest + parsed.FRESH]
        self.stack.enter_context(patch.object(parsed.time, "time_ns",
                                              side_effect=lambda: self.clock_ns[0]))

    def providers(self, openai_used=10):
        dry = {"meters": [meter("weekly", 100, self.now + WEEK)]}
        return {name: dry for name in self.cfg["providers"]} | {
            "anthropic": {"meters": [meter("weekly_all", 100, self.now + WEEK),
                                     meter("weekly_scoped", 100, self.now + WEEK)]},
            "openai": {"meters": [meter("weekly", openai_used, self.now + WEEK)]}}

    def mature(self, *run_dirs):
        for run_dir in run_dirs:
            self.clock_ns[0] = max(self.clock_ns[0],
                                   (run_dir / "run.json").stat().st_ctime_ns + parsed.FRESH)

    def fresh(self, *run_dirs):
        self.clock_ns[0] = min((d / "run.json").stat().st_ctime_ns for d in run_dirs)

    def receipt(self, name, **extra):
        run_dir, wt = config.RUNS / name, self.root / f"wt-{name}"
        run_dir.mkdir(parents=True, exist_ok=True)
        wt.mkdir(exist_ok=True)
        title = extra.get("title", f"Task {name}")
        (run_dir / "task.md").write_text(f"# {title}\n\n## Done when\n\n```bash\ntrue\n```\n")
        record.save_state(run_dir, {
            "run_id": name, "title": title, "state": "pass", "verdict": None,
            "executor": "astra", "reviewer": "spark", "rounds": 2, "round_summaries": [{}],
            "launched_session": "seat", "repo": self.repo, "worktree": str(wt),
            "branch": f"ak/{name}", "base": "main", "base_sha": "0" * 40,
            "started_at": self.now - 3600, "finished_at": self.now - 600, **extra})
        return run_dir

    def exhausted(self, name, **extra):
        return self.receipt(name, **{"state": "exhausted", "quota_dry": True,
                                     "error": "every provider is out of budget", **extra})

    def errored(self, name, **extra):
        return self.receipt(name, **{"state": "error", "error_retry_at": self.now - 1,
                                     "error_retries": 0,
                                     "error": "executor astra died on API/transport errors",
                                     **extra})

    def replace_same_mtime(self, run_dir, *, same_size=False, **changes):
        path = run_dir / "run.json"
        info, state = path.stat(), json.loads(path.read_text())
        for key, value in changes.items():
            if value is None:
                state.pop(key, None)
            else:
                state[key] = value
        tmp = run_dir / "swap.tmp"
        tmp.write_text(json.dumps(state, indent=2))
        os.utime(tmp, ns=(info.st_atime_ns, info.st_mtime_ns))
        tmp.replace(path)
        after = path.stat()
        self.assertEqual(after.st_mtime_ns, info.st_mtime_ns)
        self.assertNotEqual(after.st_ino, info.st_ino)
        if same_size:
            self.assertEqual(after.st_size, info.st_size)

    def run_pass(self, kind, *, dry_run=False):
        spawned, logs = [], []
        with parses() as opened, patch.object(record, "_parsed", wraps=record._parsed) as count, \
                patch.object(run, "spawn_bg",
                             side_effect=lambda d, *_a, **_kw: spawned.append(d.name) or 0):
            if kind == "exhausted":
                watch.resume_exhausted(self.cfg, self.providers(), dry_run=dry_run,
                                       log=logs.append, now=self.now)
            else:
                watch.resume_errored(dry_run=dry_run, log=logs.append, now=self.now)
        return spawned, logs, opened, count.call_count

    def assert_no_past(self, opened, *, exclude=()):
        self.assertEqual(set(opened) & (self.past - set(exclude)), set(), opened)

    def test_adjacent_passes_and_dry_run_skip_unchanged_and_keep_shared_records_read_only(self):
        exh_a, exh_b = self.exhausted("z-exh-a"), self.exhausted("z-exh-b")
        err_a, err_b = self.errored("z-err-a"), self.errored("z-err-b")
        self.mature(exh_a, exh_b, err_a, err_b)
        spawned, logs, opened, count = self.run_pass("exhausted", dry_run=True)
        self.assertEqual((spawned, [line.split()[2].rstrip(":") for line in logs]),
                         ([], ["z-exh-a", "z-exh-b"]))
        self.assertEqual((len(opened), count), (OLD + 6, OLD + 6))
        self.assertIsNone(record.read_state(exh_a).get("exhausted_resume_at"))
        spawned, logs, opened, count = self.run_pass("errored", dry_run=True)
        self.assertEqual((spawned, logs, opened, count),
                         ([], ["would resume z-err-a: error retry due",
                               "would resume z-err-b: error retry due"],
                          ["z-err-a", "z-err-b"], 2))
        self.assertEqual(record.read_state(err_a)["error_retries"], 0)
        shared_exh = parsed.current(exh_a / "run.json", record._state)
        shared_err = parsed.current(err_a / "run.json", record._state)
        snap_exh, snap_err = copy.deepcopy(shared_exh), copy.deepcopy(shared_err)
        spawned, _, opened, count = self.run_pass("exhausted")
        self.assertEqual((spawned, set(opened), len(opened), count),
                         (["z-exh-a", "z-exh-b"], {"z-exh-a", "z-exh-b"}, 4, 6))
        self.assert_no_past(opened)
        self.assertEqual(shared_exh, snap_exh)
        self.assertEqual(record.read_state(exh_a)["exhausted_resume_at"], self.now)
        spawned, _, opened, count = self.run_pass("errored")
        self.assertEqual((spawned, set(opened), len(opened), count),
                         (["z-err-a", "z-err-b"],
                          {"z-exh-a", "z-exh-b", "z-err-a", "z-err-b"}, 6, 8))
        self.assert_no_past(opened)
        self.assertEqual(shared_err, snap_err)
        self.assertEqual(record.read_state(err_a)["error_retries"], 1)

    def test_same_mtime_replacement_fresh_new_run_and_removal_take_effect_immediately(self):
        err_chg = self.errored("z-err-chg", error_retry_at=self.now + 1)
        exh_chg = self.exhausted("z-exh-chg", exhausted_resume_at=self.now - 10)
        self.mature(err_chg, exh_chg)
        self.assertEqual((self.run_pass("exhausted", dry_run=True)[0],
                          self.run_pass("errored", dry_run=True)[0]), ([], []))
        self.assertIsNotNone(parsed.kept(err_chg / "run.json", record._state))
        self.assertIsNotNone(parsed.kept(exh_chg / "run.json", record._state))
        self.replace_same_mtime(err_chg, same_size=True, error_retry_at=self.now)
        self.replace_same_mtime(exh_chg, exhausted_resume_at=None)
        err_new, exh_new = self.errored("z-err-new"), self.exhausted("z-exh-new")
        self.fresh(err_new, exh_new)
        spawned, logs, opened, count = self.run_pass("errored", dry_run=True)
        self.assertEqual((spawned, logs), ([], ["would resume z-err-chg: error retry due",
                                                "would resume z-err-new: error retry due"]))
        self.assert_no_past(opened)
        self.assertEqual((opened, count),
                         (["z-err-chg", "z-err-new", "z-exh-chg", "z-exh-new",
                           "z-err-chg", "z-err-new"], 6))
        self.assertIsNone(parsed.kept(err_new / "run.json", record._state))
        spawned, _, opened, _ = self.run_pass("exhausted")
        self.assertEqual(spawned, ["z-exh-chg", "z-exh-new"])
        self.assert_no_past(opened)
        self.assertIn("z-err-new", opened)  # still fresh: re-read until past FRESH
        self.mature(err_chg, exh_chg, err_new, exh_new)
        self.assertEqual(self.run_pass("errored", dry_run=True)[0], [])
        self.assertIsNotNone(parsed.kept(err_new / "run.json", record._state))
        self.assertEqual(self.run_pass("errored", dry_run=True)[2:], (["z-err-chg", "z-err-new"], 2))
        shutil.rmtree(err_new)
        (err_chg / "run.json").unlink()
        shutil.rmtree(config.RUNS / "past-000")
        self.assertEqual(self.run_pass("errored"), ([], [], [], 0))
        self.assertIsNone(parsed.kept(err_chg / "run.json", record._state))

    def test_masked_unreadable_entries_and_corrupted_cached_run_do_not_break_passes(self):
        exh_ok, err_ok = self.exhausted("z-exh-ok"), self.errored("z-err-ok")
        self.mature(exh_ok, err_ok)
        self.run_pass("exhausted", dry_run=True)
        for name, body in (("bad-torn", '{"state":'), ("bad-list", "[]"), ("bad-blank", "{}")):
            (config.RUNS / name).mkdir()
            (config.RUNS / name / "run.json").write_text(body)
        (config.RUNS / "bad-empty").mkdir()
        (config.RUNS / "bad-dir" / "run.json").mkdir(parents=True)
        if os.geteuid() != 0:
            (config.RUNS / "bad-perm").mkdir()
            perm = config.RUNS / "bad-perm" / "run.json"
            perm.write_text('{"state": "error"}')
            perm.chmod(0o000)
            self.addCleanup(lambda: perm.exists() and perm.chmod(0o600))
        (config.RUNS / "past-000" / "run.json").write_text('{"state":')
        self.mature(config.RUNS / "bad-list", config.RUNS / "bad-blank")
        _, logs_exh, opened_exh, _ = self.run_pass("exhausted", dry_run=True)
        _, logs_err, opened_err, _ = self.run_pass("errored", dry_run=True)
        self.assertTrue(any(line.startswith("would resume z-exh-ok:") for line in logs_exh))
        self.assertEqual(logs_err, ["would resume z-err-ok: error retry due"])
        self.assertFalse(any("WARN" in line for line in logs_exh + logs_err))
        self.assertNotIn("past-000", [d.name for d, _ in record.runs_now()])
        self.assert_no_past(opened_exh + opened_err, exclude=("past-000",))

    def test_merged_supersession_and_smoke_filtering_react_to_add_and_remove(self):
        exh = self.exhausted("z-exh", title="Fix widget")
        err = self.errored("z-err", title="Fix dial", branch="ak/dial")
        self.receipt("z-smoke", title="Fix widget", state="pass", merged=True,
                     repo=str(config.TMP / "smoke-1" / "acme"), finished_at=self.now - 10,
                     **{"from": "ak/dial"})
        self.receipt("bad-repo", repo={"path": "acme"}, merged=True,
                     finished_at=self.now - 10, **{"from": "ak/dial"})
        self.mature(exh, err, config.RUNS / "z-smoke")
        self.assertTrue(any("would resume z-exh:" in line
                            for line in self.run_pass("exhausted", dry_run=True)[1]))
        self.assertEqual(self.run_pass("errored", dry_run=True)[1],
                         ["would resume z-err: error retry due"])
        merged_a = self.receipt("z-merged-a", title="Fix widget", state="pass", merged=True,
                                finished_at=self.now - 30, **{"from": ["ak/dial"]})
        merged_b = self.receipt("z-merged-b", title="Fix dial (continued)", state="pass",
                                merged=True, finished_at=self.now - 20, **{"from": "ak/dial"})
        self.fresh(merged_b)
        _, logs_exh, opened_exh, _ = self.run_pass("exhausted", dry_run=True)
        _, logs_err, opened_err, _ = self.run_pass("errored", dry_run=True)
        self.assertEqual((logs_exh, logs_err), ([], []))
        self.assert_no_past(opened_exh + opened_err)
        shutil.rmtree(merged_a)
        _, logs_exh, opened_exh, _ = self.run_pass("exhausted", dry_run=True)
        self.assertTrue(any("would resume z-exh:" in line for line in logs_exh))
        self.assert_no_past(opened_exh)
        self.fresh(self.receipt("z-merged-a", title="Fix widget", state="pass", merged=True,
                                finished_at=self.now - 15))
        self.replace_same_mtime(merged_b, title=["Fix dial (continued)"])
        spawned_exh, logs_exh, opened_exh, _ = self.run_pass("exhausted")
        spawned_err, logs_err, opened_err, _ = self.run_pass("errored")
        self.assertEqual((spawned_exh, logs_exh, spawned_err, logs_err), ([], [], [], []))
        self.assert_no_past(opened_exh + opened_err)
        self.assertTrue(record.read_state(exh)["replaced"])
        self.assertNotIn("error_retry_at", record.read_state(err))
        self.assertNotIn("error_retries", record.read_state(err))

    def test_change_between_initial_scan_and_lock_uses_locked_reread(self):
        real_now = record.runs_now

        def after_scan(target, changes):
            def wrapped():
                found = real_now()
                path = target / "run.json"
                path.write_text(json.dumps({**json.loads(path.read_text()), **changes}, indent=2))
                return found
            return wrapped

        for tag, changes, expect_resume in (("stop", {"state": "stopped"}, False),
                                            ("mark", {"handback_pending": True}, True)):
            targets = [("exhausted", self.exhausted(f"z-exh-{tag}")),
                       ("errored", self.errored(f"z-err-{tag}"))]
            self.mature(*(d for _, d in targets))
            self.run_pass("exhausted", dry_run=True)
            for kind, target in targets:
                shared = parsed.current(target / "run.json", record._state)
                snap = copy.deepcopy(shared)
                with patch.object(record, "runs_now", side_effect=after_scan(target, changes)):
                    spawned, logs, opened, _ = self.run_pass(kind)
                self.assert_no_past(opened)
                self.assertEqual(shared, snap)
                if expect_resume:
                    self.assertEqual(spawned, [target.name])
                    self.assertTrue(record.read_state(target)["handback_pending"])
                else:
                    self.assertEqual((spawned, logs), ([], []))
                    self.assertEqual(record.read_state(target)["state"], "stopped")


if __name__ == "__main__":
    unittest.main()
